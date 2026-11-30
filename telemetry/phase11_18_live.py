"""Isolated live adapter for the Phase 11.18 rolling-minute scorer."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

from telemetry.experimental_shadow import METRICS
from telemetry.phase11_18_detector import (
    DEFAULT_BASELINE_CUTOFF_DATE,
    PHASE11_18_CONFIG,
    _current_reference_dates,
    _median_and_scale,
    _time_aware_references,
    _validate_baseline_cutoff_date,
    calculate_workload_adjustment,
    score_rolling_minutes,
)

LIVE_WINDOW_SECONDS = PHASE11_18_CONFIG.window_seconds
EVALUATION_STRIDE_SECONDS = PHASE11_18_CONFIG.cadence_seconds
ROBUST_Z_THRESHOLD = PHASE11_18_CONFIG.live_score_threshold
MIN_PERSISTENCE_SECONDS = PHASE11_18_CONFIG.persistence_seconds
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
                mode TEXT NOT NULL DEFAULT 'current',
                config_version TEXT NOT NULL DEFAULT 'phase11.18-baseline-v1',
                reference_dates_json TEXT NOT NULL DEFAULT '[]',
                fallback_reason TEXT,
                expected_before_adjustment REAL,
                expected_after_adjustment REAL,
                adjustment_explanation TEXT,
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
        additions = {
            "mode": "TEXT NOT NULL DEFAULT 'current'",
            "config_version": "TEXT NOT NULL DEFAULT 'phase11.18-baseline-v1'",
            "reference_dates_json": "TEXT NOT NULL DEFAULT '[]'",
            "fallback_reason": "TEXT",
            "expected_before_adjustment": "REAL",
            "expected_after_adjustment": "REAL",
            "adjustment_explanation": "TEXT",
        }
        for name, declaration in additions.items():
            if name not in columns:
                connection.execute(
                    f"ALTER TABLE phase11_18_live_decisions "
                    f"ADD COLUMN {name} {declaration}"
                )
    return store


@lru_cache(maxsize=256)
def _baseline_references(
    baseline_path: str,
    phase: str,
    slot: str,
    baseline_cutoff_date: str = DEFAULT_BASELINE_CUTOFF_DATE,
) -> dict[str, list[list[float]]]:
    from telemetry.phase11_18_detector import _clean_references

    baseline_cutoff_date = _validate_baseline_cutoff_date(baseline_cutoff_date)
    path = Path(baseline_path).resolve()
    uri = f"{path.as_uri()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        return _clean_references(
            connection,
            phase,
            slot,
            cutoff_date=baseline_cutoff_date,
        )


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


def _feature_switch(value: bool | None, config_value: bool, environment_name: str) -> bool:
    if value is not None:
        if type(value) is not bool:
            raise ValueError(f"{environment_name} must be a boolean.")
        return value
    environment_value = os.getenv(environment_name)
    if environment_value is None:
        return config_value
    normalized = environment_value.strip().lower()
    if normalized in ("1", "true", "yes", "on"):
        return True
    if normalized in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{environment_name} must be a boolean value.")


def process_phase11_18_live_sample(
    database_path: str | Path,
    baseline_database_path: str | Path,
    evaluation_timestamp: datetime,
    *,
    baseline_cutoff_date: str = DEFAULT_BASELINE_CUTOFF_DATE,
    weekday_matching: bool | None = None,
    workload_adjustment: bool | None = None,
) -> int:
    """Score the latest aligned 60 seconds; caller invokes on 15s boundaries."""
    baseline_cutoff_date = _validate_baseline_cutoff_date(baseline_cutoff_date)
    weekday_enabled = _feature_switch(
        weekday_matching,
        PHASE11_18_CONFIG.weekday_matching_enabled,
        "PHASE11_18_WEEKDAY_MATCHING",
    )
    workload_enabled = _feature_switch(
        workload_adjustment,
        PHASE11_18_CONFIG.workload_adjustment_enabled,
        "PHASE11_18_WORKLOAD_ADJUSTMENT",
    )
    mode = (
        "weekday+workload" if weekday_enabled and workload_enabled
        else "weekday" if weekday_enabled
        else "workload" if workload_enabled
        else "current"
    )
    config_version = (
        PHASE11_18_CONFIG.version
        if mode == "current"
        else f"{PHASE11_18_CONFIG.version}+{PHASE11_18_CONFIG.adaptive_version}"
    )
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
    reference_metadata: dict[str, Any] = {
        "reference_dates": [],
        "fallback": None,
        "ready": True,
    }
    try:
        if weekday_enabled:
            baseline_uri = f"{baseline_file.as_uri()}?mode=ro"
            with sqlite3.connect(baseline_uri, uri=True, timeout=5) as baseline:
                baseline.row_factory = sqlite3.Row
                reference_metadata = _time_aware_references(
                    baseline,
                    phase,
                    slot,
                    evaluated_date=local_end.date().isoformat(),
                    cutoff_date=baseline_cutoff_date,
                )
            references_by_metric = reference_metadata["references"]
        else:
            references_by_metric = _baseline_references(
                str(baseline_file), phase, slot, baseline_cutoff_date
            )
            baseline_uri = f"{baseline_file.as_uri()}?mode=ro"
            with sqlite3.connect(baseline_uri, uri=True, timeout=5) as baseline:
                reference_metadata["reference_dates"] = _current_reference_dates(
                    baseline,
                    phase,
                    slot,
                    cutoff_date=baseline_cutoff_date,
                )
            if len(reference_metadata["reference_dates"]) != PHASE11_18_CONFIG.reference_count:
                raise ValueError("Reference dates do not match the loaded baseline count.")
        if not reference_metadata["ready"]:
            raise ValueError(
                "INSUFFICIENT_DATA: only "
                f"{len(reference_metadata['reference_dates'])} clean past references; "
                f"{PHASE11_18_CONFIG.reference_count} required"
            )
    except (OSError, sqlite3.Error, ValueError) as error:
        with _connect(store) as connection:
            for metric in METRICS:
                connection.execute(
                    """
                    INSERT OR REPLACE INTO phase11_18_live_decisions
                    (evaluation_timestamp_utc,metric,window_start_utc,window_end_utc,
                     session_phase,slot_start_local,sample_count,readiness_state,status,
                     severity,threshold,injection_id,injection_start_utc,mode,
                     config_version,reference_dates_json,fallback_reason,
                     adjustment_explanation,explanation)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        latest_str, metric, times[0].isoformat(), latest_str,
                        phase, slot, len(rows), "INSUFFICIENT_DATA",
                        "INSUFFICIENT_DATA", "UNRATED", ROBUST_Z_THRESHOLD,
                        injection_id,
                        injection_start.isoformat() if injection_start else None,
                        mode,
                        config_version,
                        json.dumps(reference_metadata["reference_dates"]),
                        reference_metadata["fallback"],
                        "adjustment_not_applied",
                        f"Clean same-session baseline unavailable: {error}",
                    ),
                )
        return len(METRICS)

    history_rows: list[sqlite3.Row] = []
    history_aligned = False
    if workload_enabled:
        with sqlite3.connect(f"{live.as_uri()}?mode=ro", uri=True, timeout=5) as source:
            source.row_factory = sqlite3.Row
            history_rows = source.execute(
                """
                SELECT timestamp_utc,cpu_utilization_pct,ram_utilization_pct,
                       transaction_throughput_tps
                FROM telemetry_samples
                WHERE timestamp_utc < ?
                ORDER BY timestamp_utc DESC
                LIMIT ?
                """,
                (
                    times[0].isoformat(),
                    PHASE11_18_CONFIG.workload_history_seconds,
                ),
            ).fetchall()
        history_rows.reverse()
        history_times = [
            datetime.fromisoformat(row["timestamp_utc"]).astimezone(timezone.utc)
            for row in history_rows
        ]
        history_aligned = (
            len(history_rows) == PHASE11_18_CONFIG.workload_history_seconds
            and all(
                (right - left).total_seconds() == 1
                for left, right in zip(history_times, history_times[1:])
            )
            and (times[0] - history_times[-1]).total_seconds() == 1
            and all(
                _session_for(value.astimezone(INDIA)) == phase
                and _slot_start(value.astimezone(INDIA)) == bucket_start_local
                for value in history_times
            )
        )

    with _connect(store) as connection:
        for metric in METRICS:
            scale_floor = PHASE11_18_CONFIG.scale_floors[metric]
            references = [
                values[offset:offset + LIVE_WINDOW_SECONDS]
                for values in references_by_metric[metric]
            ]
            expected_adjustments = None
            adjustment_reasons = None
            adjustment_result = None
            if workload_enabled:
                expected_reference_means = [
                    sum(reference[offset:offset + LIVE_WINDOW_SECONDS])
                    / LIVE_WINDOW_SECONDS
                    for reference in references
                ]
                expected_before, window_scale = _median_and_scale(
                    expected_reference_means,
                    scale_floor=scale_floor,
                )
                history_start = offset - PHASE11_18_CONFIG.workload_history_seconds
                if history_aligned and history_start >= 0:
                    previous_values = [float(row[{
                        "cpu": "cpu_utilization_pct",
                        "ram": "ram_utilization_pct",
                        "tps": "transaction_throughput_tps",
                    }[metric]]) for row in history_rows]
                    previous_reference_centers = []
                    previous_reference_scales = []
                    for sample_offset in range(history_start, offset):
                        center, scale = _median_and_scale(
                            [
                                reference[sample_offset]
                                for reference in references_by_metric[metric]
                            ],
                            scale_floor=scale_floor,
                        )
                        previous_reference_centers.append(center)
                        previous_reference_scales.append(scale)
                else:
                    previous_values = []
                    previous_reference_centers = []
                    previous_reference_scales = []
                adjustment_result = calculate_workload_adjustment(
                    metric,
                    expected=expected_before,
                    robust_scale=window_scale,
                    previous_values=previous_values,
                    previous_reference_centers=previous_reference_centers,
                    previous_reference_scales=previous_reference_scales,
                )
                expected_adjustments = [
                    adjustment_result["expected_adjustment"]
                ] * LIVE_WINDOW_SECONDS
                adjustment_reasons = [
                    adjustment_result["reason"]
                ] * LIVE_WINDOW_SECONDS
            result = score_rolling_minutes(
                sample_data[metric],
                references,
                threshold=ROBUST_Z_THRESHOLD,
                scale_floor=scale_floor,
                expected_adjustments=expected_adjustments,
                adjustment_reasons=adjustment_reasons,
            )[0]
            status = str(result["status"])
            detected = status in ("HIGH_ANOMALY", "LOW_ANOMALY")
            latency = (
                (timestamp - injection_start).total_seconds()
                if detected and injection_start is not None
                else None
            )
            expected_before_adjustment = (
                result.get("expected_before_adjustment", result["expected_mean"])
            )
            expected_after_adjustment = (
                result.get("expected_after_adjustment", result["expected_mean"])
            )
            adjustment_explanation = (
                adjustment_result["reason"]
                if adjustment_result is not None
                else "disabled"
            )
            date_summary = ", ".join(reference_metadata["reference_dates"])
            fallback_summary = reference_metadata["fallback"] or "none"
            connection.execute(
                """
                INSERT OR REPLACE INTO phase11_18_live_decisions
                (evaluation_timestamp_utc,metric,window_start_utc,window_end_utc,
                 session_phase,slot_start_local,sample_count,readiness_state,status,
                 direction,severity,score,threshold,expected_value,actual_value,
                 longest_abnormal_run_seconds,detection_latency_seconds,
                 injection_id,injection_start_utc,mode,config_version,
                 reference_dates_json,fallback_reason,expected_before_adjustment,
                 expected_after_adjustment,adjustment_explanation,explanation)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    latest_str, metric, times[0].isoformat(), latest_str, phase, slot,
                    len(rows), "BASELINE_READY", status, result["direction"],
                    "UNRATED" if detected else "NONE", result["score"],
                    result["threshold"], result["expected_mean"], result["target_mean"],
                    result["longest_abnormal_run_seconds"], latency, injection_id,
                    injection_start.isoformat() if injection_start else None,
                    mode,
                    config_version,
                    json.dumps(reference_metadata["reference_dates"]),
                    reference_metadata["fallback"],
                    expected_before_adjustment,
                    expected_after_adjustment,
                    adjustment_explanation,
                    "Phase 11.18 live rolling-minute score; "
                    f"{LIVE_WINDOW_SECONDS}s window, {EVALUATION_STRIDE_SECONDS}s stride, "
                    f"{len(references)} clean same-session/same-slot baselines; "
                    f"persistence {result['longest_abnormal_run_seconds']}/"
                    f"{MIN_PERSISTENCE_SECONDS}s; mode={mode}; "
                    f"config={config_version}; references={date_summary}; "
                    f"fallback={fallback_summary}; adjustment={adjustment_explanation}; "
                    f"expected={expected_before_adjustment}->{expected_after_adjustment}.",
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
