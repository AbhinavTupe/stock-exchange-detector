"""Read-only, injection-scoped view of persisted telemetry and detector results."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

from telemetry.experimental_shadow import shadow_database_path
from telemetry.phase11_18_live import live_database_path

INDIA = ZoneInfo("Asia/Kolkata")
METRICS = ("cpu", "ram", "tps")
WORKER_STALE_SECONDS = 10


def _read_connection(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _bucket_bounds(timestamp: datetime) -> tuple[datetime, datetime, str | None]:
    local = timestamp.astimezone(INDIA)
    minute = local.hour * 60 + local.minute
    if 9 * 60 + 15 <= minute < 10 * 60:
        phase = "opening"
    elif 10 * 60 <= minute < 14 * 60 + 30:
        phase = "active_trading"
    elif 14 * 60 + 30 <= minute < 15 * 60 + 30:
        phase = "closing"
    else:
        phase = None
    local_start = local.replace(minute=(local.minute // 15) * 15, second=0, microsecond=0)
    start = local_start.astimezone(timezone.utc)
    return start, start + timedelta(minutes=15), phase


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _load_samples(
    database_path: Path, injection: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    connection = _read_connection(database_path)
    if connection is None:
        raise FileNotFoundError(f"Telemetry database is unavailable: {database_path}")
    try:
        latest_row = connection.execute(
            """SELECT timestamp_utc, source_label, cpu_utilization_pct,
                      ram_utilization_pct, transaction_throughput_tps,
                      workload_context_json
               FROM telemetry_samples ORDER BY timestamp_utc DESC LIMIT 1"""
        ).fetchone()
        if injection.get("first_sample_utc") and injection.get("last_sample_utc"):
            rows = connection.execute(
                """
            SELECT timestamp_utc, source_label, cpu_utilization_pct,
                   ram_utilization_pct, transaction_throughput_tps,
                   workload_context_json
            FROM telemetry_samples
            WHERE timestamp_utc >= ? AND timestamp_utc <= ?
            ORDER BY timestamp_utc
                """,
                (injection["first_sample_utc"], injection["last_sample_utc"]),
            ).fetchall()
        else:
            rows = []
    finally:
        connection.close()

    injected: list[dict[str, Any]] = []
    latest = None
    if latest_row is not None:
        latest = {
            "timestamp_utc": latest_row["timestamp_utc"],
            "source_label": latest_row["source_label"],
            "cpu_utilization_pct": latest_row["cpu_utilization_pct"],
            "ram_utilization_pct": latest_row["ram_utilization_pct"],
            "transaction_throughput_tps": latest_row["transaction_throughput_tps"],
            "workload_context": json.loads(latest_row["workload_context_json"]),
        }
    for row in rows:
        context = json.loads(row["workload_context_json"])
        if context.get("demo_injection_id") == injection["injection_id"]:
            sample = {
                "timestamp_utc": row["timestamp_utc"],
                "source_label": row["source_label"],
                "cpu_utilization_pct": row["cpu_utilization_pct"],
                "ram_utilization_pct": row["ram_utilization_pct"],
                "transaction_throughput_tps": row["transaction_throughput_tps"],
                "workload_context": context,
            }
            sample["is_injected_for_request"] = True
            injected.append(sample)
    return injected, latest


def _bucket_results(
    database_path: Path,
    injection_id: str,
    injected_samples: list[dict[str, Any]],
    latest_sample: dict[str, Any] | None,
    now: datetime,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for sample in injected_samples:
        sample_time = datetime.fromisoformat(sample["timestamp_utc"])
        start, end, phase = _bucket_bounds(sample_time)
        key = _utc_iso(start)
        grouped.setdefault(
            key,
            {
                "bucket_start_utc": key,
                "bucket_end_utc": _utc_iso(end),
                "session_phase": phase,
                "injected_sample_count": 0,
                "normal_sample_count": 0,
                "bucket_sample_count": 0,
                "bucket_complete": False,
                "bucket_state": "UNSUPPORTED_SESSION" if phase is None else "WAITING_FOR_BUCKET",
                "seconds_until_bucket_end": max(
                    0,
                    int((end - datetime.fromisoformat(latest_sample["timestamp_utc"])).total_seconds()),
                ) if latest_sample is not None else int((end - now).total_seconds()),
                "metrics": {},
                "combined_detectors": {},
                "injection_id": injection_id,
                "data_origin": sample["workload_context"].get("data_origin"),
            },
        )
        grouped[key]["injected_sample_count"] += 1

    if not grouped:
        return []

    connection = _read_connection(database_path)
    if connection is None:
        raise FileNotFoundError(f"Telemetry database is unavailable: {database_path}")
    shadow = _read_connection(shadow_database_path(database_path))
    try:
        for key, bucket in grouped.items():
            if bucket["session_phase"] is None:
                continue
            start = datetime.fromisoformat(bucket["bucket_start_utc"])
            end = datetime.fromisoformat(bucket["bucket_end_utc"])
            samples = connection.execute(
                """
                SELECT timestamp_utc, workload_context_json
                FROM telemetry_samples
                WHERE timestamp_utc >= ? AND timestamp_utc < ?
                """,
                (bucket["bucket_start_utc"], bucket["bucket_end_utc"]),
            ).fetchall()
            bucket["bucket_sample_count"] = len(samples)
            contexts = [
                json.loads(row["workload_context_json"]) for row in samples
            ]
            bucket["injected_sample_count"] = sum(
                context.get("demo_injection_id") == injection_id
                for context in contexts
            )
            bucket["normal_sample_count"] = sum(
                not context.get("anomaly_injected", False)
                for context in contexts
            )
            bucket["other_injection_sample_count"] = len(samples) - (
                bucket["injected_sample_count"] + bucket["normal_sample_count"]
            )

            if _table_exists(connection, "telemetry_buckets_15m"):
                persisted = connection.execute(
                    """
                    SELECT sample_count, expected_sample_count, is_complete,
                           is_contaminated, session_phase, data_origin
                    FROM telemetry_buckets_15m
                    WHERE bucket_start_utc = ?
                      AND (? IS NULL OR data_origin = ?)
                    LIMIT 1
                    """,
                    (key, bucket["data_origin"], bucket["data_origin"]),
                ).fetchone()
            else:
                persisted = None
            if persisted is not None:
                bucket["bucket_sample_count"] = persisted["sample_count"]
                bucket["expected_sample_count"] = persisted["expected_sample_count"]
                bucket["bucket_complete"] = bool(persisted["is_complete"])
                bucket["bucket_contaminated"] = bool(persisted["is_contaminated"])
                bucket["data_origin"] = persisted["data_origin"]
                bucket["bucket_state"] = (
                    "COMPLETE" if bucket["bucket_complete"] else "INCOMPLETE"
                )
            elif latest_sample is not None and datetime.fromisoformat(
                latest_sample["timestamp_utc"]
            ) >= end:
                bucket["bucket_state"] = "WAITING_FOR_PROCESSING"

            if not bucket["bucket_complete"]:
                continue
            if shadow is None:
                bucket["bucket_state"] = "WAITING_FOR_PROCESSING"
                continue
            if not _table_exists(shadow, "shadow_decisions"):
                bucket["bucket_state"] = "WAITING_FOR_PROCESSING"
                continue
            decisions = shadow.execute(
                """
                SELECT metric, experimental_status, score, threshold,
                       readiness_state, detection_timestamp_utc,
                       detection_delay_seconds, isolation_forest_status,
                       isolation_forest_score, isolation_forest_direction,
                       model_agreement
                FROM shadow_decisions
                WHERE bucket_start_utc = ? AND data_origin = ?
                """,
                (key, bucket["data_origin"]),
            ).fetchall()
            for decision in decisions:
                bucket["metrics"][decision["metric"]] = {
                    "phase11_10": {
                        "model": "PHASE 11.10",
                        "status": decision["experimental_status"],
                        "score": decision["score"],
                        "threshold": decision["threshold"],
                        "readiness_state": decision["readiness_state"],
                        "detection_timestamp_utc": decision["detection_timestamp_utc"],
                        "processing_timestamp_utc": decision["detection_timestamp_utc"],
                        "result_timestamp_utc": bucket["bucket_end_utc"],
                        "result_granularity": "bucket-level",
                        "window_start_utc": bucket["bucket_start_utc"],
                        "window_end_utc": bucket["bucket_end_utc"],
                        "injection_id": injection_id,
                        "association": "exact injection sample in this completed bucket",
                    },
                    "isolation_forest": {
                        "model": "ISOLATION FOREST",
                        "status": decision["isolation_forest_status"],
                        "score": decision["isolation_forest_score"],
                        "threshold": None,
                        "readiness_state": decision["readiness_state"],
                        "detection_timestamp_utc": decision["detection_timestamp_utc"],
                        "processing_timestamp_utc": decision["detection_timestamp_utc"],
                        "result_timestamp_utc": bucket["bucket_end_utc"],
                        "result_granularity": "bucket-level",
                        "window_start_utc": bucket["bucket_start_utc"],
                        "window_end_utc": bucket["bucket_end_utc"],
                        "injection_id": injection_id,
                        "association": "exact injection sample in this completed bucket",
                    },
                    "agreement": decision["model_agreement"],
                }
                bucket["combined_detectors"].setdefault(
                    "isolation_forest",
                    {
                        "model": "ISOLATION FOREST",
                        "scope": "COMBINED_CPU_RAM_TPS",
                        "status": decision["isolation_forest_status"],
                        "score": decision["isolation_forest_score"],
                        "result_timestamp_utc": bucket["bucket_end_utc"],
                        "processing_timestamp_utc": decision[
                            "detection_timestamp_utc"
                        ],
                        "window_start_utc": bucket["bucket_start_utc"],
                        "window_end_utc": bucket["bucket_end_utc"],
                        "injection_id": injection_id,
                    },
                )
            if all(metric in bucket["metrics"] for metric in METRICS):
                bucket["bucket_state"] = "EVALUATED"
            else:
                bucket["bucket_state"] = "WAITING_FOR_PROCESSING"
    finally:
        connection.close()
        if shadow is not None:
            shadow.close()

    return sorted(grouped.values(), key=lambda bucket: bucket["bucket_start_utc"])


def build_injection_monitor(
    database_path: str | Path,
    injection: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build current-injection results using only persisted matching IDs."""
    database = Path(database_path)
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    injection_id = injection["injection_id"]
    injected_samples, latest_sample = _load_samples(database, injection)
    live_store = _read_connection(live_database_path(database))
    phase18_decisions: list[dict[str, Any]] = []
    if live_store is not None:
        try:
            live_columns = {
                row["name"]
                for row in live_store.execute(
                    "PRAGMA table_info(phase11_18_live_decisions)"
                )
            } if _table_exists(live_store, "phase11_18_live_decisions") else set()
            if "injection_id" in live_columns:
                phase18_decisions = [
                    dict(row)
                    for row in live_store.execute(
                        """
                        SELECT evaluation_timestamp_utc, metric, window_start_utc,
                               window_end_utc, session_phase, slot_start_local,
                               sample_count, readiness_state, status, direction,
                               severity, score, threshold, detection_latency_seconds,
                               injection_id, explanation
                        FROM phase11_18_live_decisions
                        WHERE injection_id = ?
                        ORDER BY evaluation_timestamp_utc, metric
                        """,
                        (injection_id,),
                    )
                ]
        finally:
            live_store.close()

    buckets = _bucket_results(
        database, injection_id, injected_samples, latest_sample, current_time
    )
    targets = injection["metric_targets"]
    target_metrics = list(targets)
    latest_by_metric = {
        metric: max(
            (row for row in phase18_decisions if row["metric"] == metric),
            key=lambda row: row["evaluation_timestamp_utc"],
            default=None,
        )
        for metric in target_metrics
    }
    phase18_status: dict[str, dict[str, Any]] = {}
    for metric, decision in latest_by_metric.items():
        if decision is None:
            status = (
                "UNSUPPORTED_SESSION"
                if buckets and all(bucket["session_phase"] is None for bucket in buckets)
                else "WAITING_FOR_EVALUATION"
            )
        elif decision["readiness_state"] != "BASELINE_READY":
            status = "BASELINE_UNAVAILABLE"
        elif decision["status"] in ("HIGH_ANOMALY", "LOW_ANOMALY"):
            status = decision["status"]
        else:
            status = "NO_ANOMALY_DETECTED"
        phase18_status[metric] = {
            "model": "PHASE 11.18",
            "status": status,
            "decision": decision,
            "injection_id": injection_id if decision else None,
        }

    expected_end = None
    if injection.get("started_at_utc") and injection.get("duration_seconds") is not None:
        expected_end = (
            datetime.fromisoformat(injection["started_at_utc"])
            + timedelta(seconds=injection["duration_seconds"])
        ).astimezone(timezone.utc)
    actual_start = datetime.fromisoformat(injection["started_at_utc"]) if injection.get("started_at_utc") else None
    elapsed = (
        max(
            0.0,
            (datetime.fromisoformat(latest_sample["timestamp_utc"]) - actual_start).total_seconds(),
        )
        if actual_start and latest_sample
        else 0.0
    )
    observation_elapsed = max(
        0.0,
        elapsed - float(injection["duration_seconds"] or 0),
    )
    if injection["status"] in ("completed", "stopped", "expired"):
        elapsed = min(elapsed, float(injection["duration_seconds"] or elapsed))
    persisted_samples = int(injection["samples_injected"])
    observed_samples = len(injected_samples)
    lifecycle = "SCHEDULED"
    worker_status = "UNKNOWN"
    database_modified = datetime.fromtimestamp(database.stat().st_mtime, timezone.utc)
    worker_age = max(0.0, (current_time - database_modified).total_seconds())
    worker_status = (
        "RUNNING"
        if latest_sample is not None and worker_age <= WORKER_STALE_SECONDS
        else "STALE"
    )
    if injection.get("execution_error") or injection["status"] == "failed":
        lifecycle = "ERROR"
    elif (
        worker_status == "STALE"
        and (
            injection["status"] in ("pending", "active")
            or any(bucket["bucket_state"] not in ("EVALUATED", "UNSUPPORTED_SESSION")
                   for bucket in buckets)
        )
    ):
        lifecycle = "ERROR"
    elif injection["status"] == "active":
        lifecycle = "ACTIVE"
    elif injection["status"] == "pending":
        lifecycle = "SCHEDULED"
    elif observed_samples == 0:
        lifecycle = "PARTIAL"
    elif any(bucket["session_phase"] is None for bucket in buckets):
        lifecycle = "PARTIAL"
    elif buckets and all(bucket["bucket_state"] == "EVALUATED" for bucket in buckets):
        lifecycle = "EVALUATED"
    elif phase18_decisions:
        lifecycle = "OBSERVING"
    elif injection["status"] in ("completed", "stopped", "expired"):
        lifecycle = "COMPLETED"
    if (
        lifecycle != "ERROR"
        and
        injection["status"] in ("completed", "stopped", "expired")
        and observed_samples != persisted_samples
    ):
        lifecycle = "PARTIAL"
    if lifecycle != "ERROR" and injection["status"] in (
        "completed", "stopped", "expired"
    ) and any(
        bucket["bucket_state"] == "UNSUPPORTED_SESSION" for bucket in buckets
    ):
        lifecycle = "PARTIAL"
    if lifecycle != "ERROR" and injection["status"] in (
        "completed", "stopped", "expired"
    ) and (
        any(
            decision["readiness_state"] != "BASELINE_READY"
            for decision in phase18_decisions
        )
        or any(
            metric_result["phase11_10"]["readiness_state"] != "BASELINE_READY"
            for bucket in buckets
            for metric_result in bucket["metrics"].values()
        )
    ):
        lifecycle = "PARTIAL"

    chart_samples: list[dict[str, Any]] = []
    if injected_samples:
        first = datetime.fromisoformat(injected_samples[0]["timestamp_utc"])
        last = datetime.fromisoformat(injected_samples[-1]["timestamp_utc"])
        chart_start = _utc_iso(first - timedelta(seconds=60))
        chart_end = _utc_iso(last + timedelta(seconds=60))
        connection = _read_connection(database)
        if connection is not None:
            try:
                for row in connection.execute(
                    """
                    SELECT timestamp_utc, source_label, cpu_utilization_pct,
                           ram_utilization_pct, transaction_throughput_tps,
                           workload_context_json
                    FROM telemetry_samples
                    WHERE timestamp_utc >= ? AND timestamp_utc <= ?
                    ORDER BY timestamp_utc
                    LIMIT 4000
                    """,
                    (chart_start, chart_end),
                ):
                    context = json.loads(row["workload_context_json"])
                    chart_samples.append(
                        {
                            "timestamp_utc": row["timestamp_utc"],
                            "source_label": row["source_label"],
                            "cpu_utilization_pct": row["cpu_utilization_pct"],
                            "ram_utilization_pct": row["ram_utilization_pct"],
                            "transaction_throughput_tps": row["transaction_throughput_tps"],
                            "workload_context": context,
                            "is_injected_for_request": (
                                context.get("demo_injection_id") == injection_id
                            ),
                        }
                    )
            finally:
                connection.close()

    return {
        "lifecycle": lifecycle,
        "injection_status": injection["status"],
        "injection_id": injection_id,
        "metric_targets": targets,
        "requested_at_utc": injection["requested_at_utc"],
        "scheduled_start_utc": injection.get("scheduled_start_utc"),
        "started_at_utc": injection.get("started_at_utc"),
        "expected_end_utc": _utc_iso(expected_end) if expected_end else None,
        "ended_at_utc": injection.get("stopped_at_utc"),
        "duration_seconds": injection["duration_seconds"],
        "elapsed_simulated_seconds": elapsed,
        "observation_elapsed_simulated_seconds": observation_elapsed,
        "persisted_injected_sample_count": persisted_samples,
        "observed_injected_sample_count": observed_samples,
        "first_injected_sample_utc": (
            injected_samples[0]["timestamp_utc"] if injected_samples else None
        ),
        "last_injected_sample_utc": (
            injected_samples[-1]["timestamp_utc"] if injected_samples else None
        ),
        "metric_sample_counts": injection["metric_sample_counts"],
        "latest_sample": latest_sample,
        "phase11_18": {
            "status": (
                "UNSUPPORTED_SESSION"
                if phase18_status and all(
                    row["status"] == "UNSUPPORTED_SESSION"
                    for row in phase18_status.values()
                )
                else "READY" if phase18_decisions
                else "WAITING_FOR_EVALUATION"
            ),
            "metrics": phase18_status,
            "has_anomaly": any(
                decision["status"] in ("HIGH_ANOMALY", "LOW_ANOMALY")
                for decision in phase18_decisions
            ),
            "latest_status_by_metric": {
                metric: {
                    "status": decision["status"],
                    "readiness_state": decision["readiness_state"],
                    "evaluation_timestamp_utc": decision[
                        "evaluation_timestamp_utc"
                    ],
                }
                if decision is not None
                else None
                for metric, decision in latest_by_metric.items()
            },
            "decisions": phase18_decisions[-120:],
        },
        "buckets": buckets,
        "chart_samples": chart_samples,
        "worker_status": worker_status,
        "errors": [injection["execution_error"]] if injection.get("execution_error") else [],
    }
