"""Isolated live adapter for the Phase 11.18 rolling-minute scorer."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

from telemetry.experimental_shadow import METRICS
from telemetry.phase11_18_detector import score_rolling_minutes

LIVE_WINDOW_SECONDS = 60
EVALUATION_STRIDE_SECONDS = 15
ROBUST_Z_THRESHOLD = 4.0
MIN_PERSISTENCE_SECONDS = 10
INDIA = ZoneInfo("Asia/Kolkata")


def live_database_path(database_path: str | Path) -> Path:
    path = Path(database_path).resolve()
    return path.with_name(f"{path.stem}.phase11_18-live.sqlite3")


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


def initialize_live_store(database_path: str | Path) -> Path:
    store = live_database_path(database_path)
    with _connect(store) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS phase11_18_live_decisions (
                evaluation_timestamp_utc TEXT NOT NULL,
                metric TEXT NOT NULL CHECK(metric IN ('cpu','ram','tps')),
                window_start_utc TEXT,
                window_end_utc TEXT,
                session_phase TEXT,
                slot_start_local TEXT,
                sample_count INTEGER NOT NULL,
                readiness_state TEXT NOT NULL,
                status TEXT NOT NULL,
                direction TEXT,
                severity TEXT NOT NULL,
                score REAL,
                threshold REAL NOT NULL,
                expected_value REAL,
                actual_value REAL,
                longest_abnormal_run_seconds INTEGER,
                detection_latency_seconds REAL,
                injection_id TEXT,
                injection_start_utc TEXT,
                explanation TEXT NOT NULL,
                PRIMARY KEY(evaluation_timestamp_utc, metric)
            )
            """
        )
        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(phase11_18_live_decisions)"
            )
        }
        if "injection_id" not in columns:
            connection.execute(
                "ALTER TABLE phase11_18_live_decisions ADD COLUMN injection_id TEXT"
            )
    return store


@lru_cache(maxsize=256)
def _baseline_references(
    baseline_path: str, phase: str, slot: str
) -> dict[str, list[list[float]]]:
    from telemetry.phase11_18_detector import _clean_references

    path = Path(baseline_path).resolve()
    uri = f"{path.as_uri()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=5) as connection:
        return _clean_references(connection, phase, slot)


def _session_for(local: datetime) -> str | None:
    minute = local.hour * 60 + local.minute
    if 9 * 60 + 15 <= minute < 10 * 60:
        return "opening"
    if 10 * 60 <= minute < 14 * 60 + 30:
        return "active_trading"
    if 14 * 60 + 30 <= minute < 15 * 60 + 30:
        return "closing"
    return None


def _slot_start(local: datetime) -> datetime:
    return local.replace(minute=(local.minute // 15) * 15, second=0, microsecond=0)


def process_phase11_18_live_sample(
    database_path: str | Path,
    baseline_database_path: str | Path,
    evaluation_timestamp: datetime,
) -> int:
    """Score the latest aligned 60 seconds; caller invokes on 15s boundaries."""
    timestamp = evaluation_timestamp.astimezone(timezone.utc)
    if timestamp.second % EVALUATION_STRIDE_SECONDS != 0:
        return 0
    store = initialize_live_store(database_path)
    live = Path(database_path).resolve()
    with sqlite3.connect(f"{live.as_uri()}?mode=ro", uri=True, timeout=5) as source:
        source.row_factory = sqlite3.Row
        rows = source.execute(
            """
            SELECT timestamp_utc,cpu_utilization_pct,ram_utilization_pct,
                   transaction_throughput_tps,workload_context_json
            FROM telemetry_samples
            WHERE timestamp_utc<=?
            ORDER BY timestamp_utc DESC LIMIT ?
            """,
            (timestamp.isoformat(), LIVE_WINDOW_SECONDS),
        ).fetchall()
    rows.reverse()
    if len(rows) < LIVE_WINDOW_SECONDS:
        return 0

    times = [datetime.fromisoformat(row["timestamp_utc"]).astimezone(timezone.utc) for row in rows]
    if any((right - left).total_seconds() != 1 for left, right in zip(times, times[1:])):
        return 0
    local_end = timestamp.astimezone(INDIA)
    phase = _session_for(local_end)
    slot_start = _slot_start(local_end)
    slot = slot_start.strftime("%H:%M")
    bucket_start_local = slot_start
    if phase is None or any(
        _session_for(value.astimezone(INDIA)) != phase
        or _slot_start(value.astimezone(INDIA)) != bucket_start_local
        for value in times
    ):
        return 0
    offset = int((times[0].astimezone(INDIA) - bucket_start_local).total_seconds())
    if offset < 0 or offset + LIVE_WINDOW_SECONDS > 900:
        return 0

    sample_data = {
        metric: [
            float(row[column])
            for row in rows
        ]
        for metric, column in (
            ("cpu", "cpu_utilization_pct"),
            ("ram", "ram_utilization_pct"),
            ("tps", "transaction_throughput_tps"),
        )
    }
    injected_samples: list[tuple[datetime, str | None]] = []
    for row, sample_time in zip(rows, times, strict=True):
        context = json.loads(row["workload_context_json"])
        if context.get("anomaly_injected"):
            injected_samples.append((sample_time, context.get("demo_injection_id")))
    injection_start = min((value[0] for value in injected_samples), default=None)
    injection_id = injected_samples[0][1] if injected_samples else None
    latest_str = timestamp.isoformat()
    baseline_file = Path(baseline_database_path).resolve()
    try:
        references_by_metric = _baseline_references(
            str(baseline_file), phase, slot
        )
    except (OSError, sqlite3.Error, ValueError) as error:
        with _connect(store) as connection:
            for metric in METRICS:
                connection.execute(
                    """
                    INSERT OR REPLACE INTO phase11_18_live_decisions
                    (evaluation_timestamp_utc,metric,window_start_utc,window_end_utc,
                     session_phase,slot_start_local,sample_count,readiness_state,status,
                     severity,threshold,injection_id,injection_start_utc,explanation)
                    VALUES(?,?,?,?,?,?,?,'INSUFFICIENT_DATA','INSUFFICIENT_DATA',
                           'UNRATED',?,?,?,?)
                    """,
                    (
                        latest_str, metric, times[0].isoformat(), latest_str,
                        phase, slot, len(rows), ROBUST_Z_THRESHOLD,
                        injection_id,
                        injection_start.isoformat() if injection_start else None,
                        f"Clean same-session baseline unavailable: {error}",
                    ),
                )
        return len(METRICS)

    with _connect(store) as connection:
        for metric in METRICS:
            scale_floor = 150.0 if metric == "tps" else 1.0
            references = [
                values[offset:offset + LIVE_WINDOW_SECONDS]
                for values in references_by_metric[metric]
            ]
            result = score_rolling_minutes(
                sample_data[metric],
                references,
                threshold=ROBUST_Z_THRESHOLD,
                scale_floor=scale_floor,
            )[0]
            status = str(result["status"])
            detected = status in ("HIGH_ANOMALY", "LOW_ANOMALY")
            latency = (
                (timestamp - injection_start).total_seconds()
                if detected and injection_start is not None
                else None
            )
            connection.execute(
                """
                INSERT OR REPLACE INTO phase11_18_live_decisions
                (evaluation_timestamp_utc,metric,window_start_utc,window_end_utc,
                 session_phase,slot_start_local,sample_count,readiness_state,status,
                 direction,severity,score,threshold,expected_value,actual_value,
                 longest_abnormal_run_seconds,detection_latency_seconds,
                 injection_id,injection_start_utc,explanation)
                VALUES(?,?,?,?,?,?,?,'BASELINE_READY',?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    latest_str, metric, times[0].isoformat(), latest_str, phase, slot,
                    len(rows), status, result["direction"],
                    "UNRATED" if detected else "NONE", result["score"],
                    result["threshold"], result["expected_mean"], result["target_mean"],
                    result["longest_abnormal_run_seconds"], latency, injection_id,
                    injection_start.isoformat() if injection_start else None,
                    "Phase 11.18 live rolling-minute score; "
                    f"{LIVE_WINDOW_SECONDS}s window, {EVALUATION_STRIDE_SECONDS}s stride, "
                    f"{len(references)} clean same-session/same-slot baselines; "
                    f"persistence {result['longest_abnormal_run_seconds']}/"
                    f"{MIN_PERSISTENCE_SECONDS}s.",
                ),
            )
    return len(METRICS)


def read_live_results(
    database_path: str | Path, *, limit: int = 12
) -> dict[str, Any]:
    store = live_database_path(database_path)
    if not store.is_file():
        return {
            "status": "NOT_STARTED",
            "readiness_state": "INSUFFICIENT_DATA",
            "label": "PHASE 11.18 LIVE · EXPERIMENTAL / DEMO ONLY",
            "window_seconds": LIVE_WINDOW_SECONDS,
            "stride_seconds": EVALUATION_STRIDE_SECONDS,
            "items": [],
        }
    with sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(phase11_18_live_decisions)"
            )
        }
        rows = connection.execute(
            """
            SELECT * FROM phase11_18_live_decisions
            WHERE evaluation_timestamp_utc=(
              SELECT MAX(evaluation_timestamp_utc) FROM phase11_18_live_decisions
            )
            ORDER BY metric
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        injection_column = "injection_id" if "injection_id" in columns else "NULL AS injection_id"
        detections = connection.execute(
            f"""
            SELECT phase11_18_live_decisions.*, {injection_column}
            FROM phase11_18_live_decisions
            WHERE status IN ('HIGH_ANOMALY','LOW_ANOMALY')
              AND injection_start_utc IS NOT NULL
            ORDER BY evaluation_timestamp_utc
            """
        ).fetchall()
    items = [dict(row) for row in rows]
    latest_detection_by_metric: dict[str, dict[str, Any]] = {}
    recent_detections = []
    for row in detections:
        value = dict(row)
        previous = latest_detection_by_metric.get(row["metric"])
        if previous is not None:
            injection_id = value.get("injection_id")
            previous_injection_id = previous.get("injection_id")
            same_injection = injection_id is not None and injection_id == previous_injection_id
            within_same_injection = (
                injection_id is None
                and previous_injection_id is None
                and (
                    datetime.fromisoformat(row["evaluation_timestamp_utc"])
                    - datetime.fromisoformat(previous["evaluation_timestamp_utc"])
                ).total_seconds() <= 60
            )
            if same_injection or within_same_injection:
                continue
        latest_detection_by_metric[row["metric"]] = value
        recent_detections.append(value)
    recent_detections.sort(
        key=lambda item: item["evaluation_timestamp_utc"], reverse=True
    )
    states = {row["readiness_state"] for row in items}
    readiness = (
        "BASELINE_READY" if states == {"BASELINE_READY"}
        else "WARMING_UP" if "WARMING_UP" in states
        else "INSUFFICIENT_DATA" if items
        else "WARMING_UP"
    )
    return {
        "status": "READY" if readiness == "BASELINE_READY" else readiness,
        "readiness_state": readiness,
        "label": "PHASE 11.18 LIVE · EXPERIMENTAL / DEMO ONLY",
        "window_seconds": LIVE_WINDOW_SECONDS,
        "stride_seconds": EVALUATION_STRIDE_SECONDS,
        "evaluation_timestamp_utc": items[0]["evaluation_timestamp_utc"] if items else None,
        "items": items,
        "recent_injection_detections": recent_detections[:limit],
    }
