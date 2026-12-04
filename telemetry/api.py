"""Read-only local API for persisted NSE_SIM telemetry and anomaly events."""

from contextlib import contextmanager
import csv
from datetime import date, datetime, timedelta, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import sqlite3
from typing import Any, Callable, Iterator, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from telemetry.config import load_config
from telemetry.experimental_shadow import read_shadow_results
from telemetry.phase11_21_injection_monitor import build_injection_monitor
from telemetry.phase11_18_live import live_database_path, read_live_results
from telemetry.postgres_copy import (
    DEFAULT_SCHEMA as DEFAULT_POSTGRES_SCHEMA,
    POSTGRES_DSN_ENV,
    _validate_schema_name,
)
from telemetry.postgres_mirror import (
    postgres_mirror_failure_count,
    postgres_primary_degraded,
    postgres_primary_outbox_depth,
    postgres_write_enabled,
    write_backend_mode,
)

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles
from fastapi import Request

from telemetry.storage import (
    MAX_DEMO_CPU_DEVIATION_PCT,
    MAX_DEMO_INJECTION_SIMULATED_SECONDS,
    MAX_METRIC_DEMO_INJECTION_SECONDS,
    get_demo_injection_status,
    get_metric_demo_injection_by_id,
    get_metric_demo_injection_status,
    start_demo_injection,
    start_metric_demo_injection,
    stop_demo_injection,
    stop_metric_demo_injection,
)
from telemetry.short_window import process_completed_short_windows

MAX_QUERY_LIMIT = 500
MAX_PHASE11_18_GRAPH_HOURS = 168
PHASE11_18_EVALUATIONS_PER_MINUTE = 4
READ_BACKEND_ENV = "TELEMETRY_READ_BACKEND"
POSTGRES_SCHEMA_ENV = "TELEMETRY_POSTGRES_SCHEMA"
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
TELEMETRY_COLUMNS = {
    "timestamp_utc",
    "source_label",
    "cpu_utilization_pct",
    "ram_utilization_pct",
    "transaction_throughput_tps",
    "workload_context_json",
}
ANOMALY_COLUMNS = {
    "timestamp_utc",
    "host_label",
    "source_label",
    "actual_cpu_pct",
    "expected_cpu_pct",
    "dynamic_threshold_pct",
    "anomaly_score",
    "severity",
    "explanation",
}
BUCKET_ANALYSIS_15M_COLUMNS = {
    "data_origin",
    "bucket_start_utc",
    "bucket_end_utc",
    "trading_date",
    "session_phase",
    "slot_start_local",
    "sample_count",
    "unique_second_count",
    "expected_sample_count",
    "coverage_pct",
    "invalid_count",
    "duplicate_second_count",
    "injected_sample_count",
    "cpu_mean_pct",
    "cpu_median_pct",
    "cpu_max_pct",
    "cpu_mad_pct",
    "ram_mean_pct",
    "throughput_mean_tps",
    "is_complete",
    "is_contaminated",
    "is_trading_day",
}
CPU_BUCKET_BASELINE_15M_COLUMNS = {
    "readiness_state",
    "selected_bucket_count",
    "candidate_trading_days_searched",
    "cpu_median_pct",
    "cpu_mad_pct",
    "selected_bucket_starts_json",
    "explanation",
    "computed_at_utc",
}
OFFICIAL_BUCKET_DECISION_COLUMNS = {
    "data_origin",
    "bucket_start_utc",
    "bucket_end_utc",
    "trading_date",
    "session_phase",
    "slot_start_local",
    "readiness_state",
    "status",
    "scoring_version",
    "score",
    "score_threshold",
    "baseline_median_pct",
    "baseline_mad_pct",
    "robust_scale_pct",
    "cpu_deviation_pct",
    "expected_lower_pct",
    "expected_upper_pct",
    "target_cpu_mean_pct",
    "target_cpu_median_pct",
    "target_cpu_max_pct",
    "high_utilization_pct",
    "decision_reason",
    "decided_at_utc",
}


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database_available: bool
    synthetic_label: str
    mode: Literal[
        "REAL-TIME",
        "ACCELERATED SIMULATION",
        "DISPOSABLE TEST FIXTURE",
    ]
    simulation_speed: int
    postgres_mirror_failures: int | None = None
    write_mode: str
    outbox_depth: int | None = None
    degraded: bool


class TelemetrySampleResponse(BaseModel):
    timestamp_utc: str
    source_label: str
    cpu_utilization_pct: float
    ram_utilization_pct: float
    transaction_throughput_tps: int
    workload_context: dict[str, Any]


class TelemetryResponse(BaseModel):
    count: int
    items: list[TelemetrySampleResponse]


class MetricDecisionResponse(BaseModel):
    status: Literal[
        "NORMAL",
        "HIGH_ANOMALY",
        "LOW_ANOMALY",
        "INSUFFICIENT_DATA",
        "WARMING_UP",
    ]
    readiness_state: Literal[
        "INSUFFICIENT_DATA", "WARMING_UP", "BASELINE_READY"
    ]
    target_median: float | None
    baseline_median: float | None
    baseline_mad: float | None
    robust_scale: float | None
    high_score: float | None
    low_score: float | None
    score: float | None
    score_threshold: float
    expected_lower: float | None
    expected_upper: float | None
    baseline_bucket_count: int
    baseline_search_trading_days: int
    consecutive_anomaly_count: int
    consecutive_anomaly_duration_seconds: int
    explanation: str


class EarlyWarningResponse(BaseModel):
    metric: Literal["cpu", "ram", "tps"]
    status: Literal["NORMAL", "EARLY_WARNING", "INSUFFICIENT_DATA", "WARMING_UP"]
    readiness_state: Literal["INSUFFICIENT_DATA", "WARMING_UP", "BASELINE_READY"]
    window_start_utc: str
    window_end_utc: str
    trading_date: str
    session_phase: Literal["opening", "active_trading", "closing"]
    slot_start_local: str
    sample_count: int
    coverage_pct: float
    target_median: float | None
    baseline_median: float | None
    baseline_mad: float | None
    robust_scale: float | None
    score: float | None
    high_score: float | None
    low_score: float | None
    score_threshold: float
    selected_bucket_count: int
    drift_confirmed: bool
    explanation: str


class EarlyWarningListResponse(BaseModel):
    count: int
    items: list[EarlyWarningResponse]


class Anomaly15mResponse(BaseModel):
    target_start_utc: str
    target_end_utc: str
    target_start_ist: str
    target_end_ist: str
    session_label: str
    data_origin: Literal["live", "historical_synthetic", "accelerated_simulation"]
    slot_start_local: str
    target_sample_count: int
    target_expected_sample_count: int
    target_coverage_pct: float
    target_cpu_mean_pct: float | None
    target_cpu_median_pct: float | None
    target_cpu_max_pct: float | None
    target_cpu_mad_pct: float | None
    target_high_utilization_pct: float | None
    target_ram_mean_pct: float | None
    target_throughput_mean_tps: float | None
    baseline_bucket_count: int
    baseline_search_trading_days: int
    baseline_cpu_median_pct: float | None
    baseline_cpu_mad_pct: float | None
    baseline_robust_scale_pct: float | None
    expected_cpu_lower_pct: float | None
    expected_cpu_upper_pct: float | None
    cpu_deviation_pct: float | None
    anomaly_score: float | None
    score_threshold: float | None
    scoring_version: str
    baseline_bucket_starts_utc: list[str]
    readiness_state: Literal[
        "INSUFFICIENT_DATA", "WARMING_UP", "BASELINE_READY"
    ]
    official_decision_status: Literal[
        "NORMAL",
        "ANOMALOUS",
        "INSUFFICIENT_DATA",
        "WARMING_UP",
        "PENDING_CONFIGURATION",
    ]
    status: Literal[
        "NORMAL",
        "ANOMALOUS",
        "INSUFFICIENT_DATA",
        "WARMING_UP",
        "PENDING_CONFIGURATION",
    ]
    explanation: str
    analysis_timestamp_utc: str
    reference_start_utc: str | None = None
    reference_end_utc: str | None = None
    reference_sample_count: int | None = None
    reference_usable_sample_count: int | None = None
    reference_expected_sample_count: int | None = None
    reference_raw_coverage_pct: float | None = None
    reference_coverage_pct: float | None = None
    reference_cpu_mean_pct: float | None = None
    reference_cpu_median_pct: float | None = None
    reference_cpu_max_pct: float | None = None
    reference_cpu_mad_pct: float | None = None
    cpu_deviation_score: float | None = None
    cpu_variability_ratio: float | None = None
    reference_ram_mean_pct: float | None = None
    reference_throughput_mean_tps: float | None = None
    anomaly_count: int | None = None
    sustained_anomaly_duration_seconds: float | None = None
    reference_excluded_count: int | None = None
    reference_contaminated: bool | None = None
    target_invalid_count: int
    reference_invalid_count: int | None = None
    target_duplicate_second_count: int
    reference_duplicate_second_count: int | None = None
    target_contaminated: bool = False
    metric_decisions: dict[str, MetricDecisionResponse] = Field(default_factory=dict)


class Anomaly15mListResponse(BaseModel):
    count: int
    items: list[Anomaly15mResponse]


class HistoricalPointResponse(BaseModel):
    local_date: str
    sample_count: int
    cpu_mean_pct: float
    ram_mean_pct: float
    throughput_mean_tps: float


class HistoricalCoverageResponse(BaseModel):
    sample_count: int
    expected_sample_count: int
    coverage_pct: float
    first_sample_utc: str | None
    last_sample_utc: str | None
    complete: bool


class HistoricalResponse(BaseModel):
    days: int
    source: str
    synthetic_label: str
    aggregation: str
    units: dict[str, str]
    requested_start_utc: str
    as_of_utc: str
    status: Literal["complete", "partial", "empty"]
    coverage: HistoricalCoverageResponse
    means: dict[str, float | None]
    daily_series: list[HistoricalPointResponse]


class AnomalyEventResponse(BaseModel):
    timestamp_utc: str
    last_timestamp_utc: str | None
    closed_at_utc: str | None
    status: Literal["open", "closed"] | None
    host_label: str
    source_label: str
    actual_cpu_pct: float
    expected_cpu_pct: float
    dynamic_threshold_pct: float
    anomaly_score: float
    severity: str
    explanation: str
    workload_context_key: str | None
    sample_count: int | None
    max_anomaly_score: float | None


class AnomalyEventsResponse(BaseModel):
    count: int
    items: list[AnomalyEventResponse]


class DemoInjectionRequest(BaseModel):
    duration_seconds: int = Field(
        default=10, ge=5, le=MAX_DEMO_INJECTION_SIMULATED_SECONDS
    )
    cpu_deviation_pct: float = Field(
        default=30,
        ge=5,
        le=MAX_DEMO_CPU_DEVIATION_PCT,
        allow_inf_nan=False,
    )


class DemoInjectionResponse(BaseModel):
    injection_id: str | None
    status: Literal["idle", "pending", "active", "completed", "stopped", "expired"]
    requested_at_utc: str | None
    expires_at_utc: str | None
    started_at_utc: str | None
    stopped_at_utc: str | None
    duration_seconds: int | None
    first_sample_utc: str | None
    cpu_deviation_pct: float | None
    samples_injected: int
    last_sample_utc: str | None


class MetricInjectionTarget(BaseModel):
    direction: Literal["HIGH", "LOW"]
    target_value: float = Field(allow_inf_nan=False)


class MetricDemoInjectionRequest(BaseModel):
    duration_seconds: int = Field(ge=1, le=MAX_METRIC_DEMO_INJECTION_SECONDS)
    metric_targets: dict[Literal["cpu", "ram", "tps"], MetricInjectionTarget]
    scheduled_start_utc: datetime | None = None


class MetricDemoInjectionResponse(BaseModel):
    injection_id: str | None
    status: Literal[
        "idle", "pending", "active", "completed", "stopped", "expired", "failed"
    ]
    requested_at_utc: str | None
    scheduled_start_utc: str | None
    started_at_utc: str | None
    stopped_at_utc: str | None
    duration_seconds: int | None
    actual_duration_seconds: float
    metric_targets: dict[str, MetricInjectionTarget]
    samples_injected: int
    metric_sample_counts: dict[str, int]
    first_sample_utc: str | None
    last_sample_utc: str | None
    execution_error: str | None


def _require_local_demo_request(request: Request) -> None:
    client_host = request.client.host if request.client is not None else ""
    try:
        if not ipaddress.ip_address(client_host).is_loopback:
            raise HTTPException(
                status_code=403,
                detail="Demo injection controls are available only from localhost.",
            )
    except ValueError as error:
        raise HTTPException(
            status_code=403,
            detail="Demo injection controls are available only from localhost.",
        ) from error

    origin = request.headers.get("origin")
    if origin is not None:
        parsed_origin = urlsplit(origin)
        if (
            parsed_origin.scheme != request.url.scheme
            or parsed_origin.netloc.lower() != request.headers.get("host", "").lower()
        ):
            raise HTTPException(
                status_code=403,
                detail="Cross-origin demo injection requests are not allowed.",
            )


def _injection_response(
    state: dict[str, Any] | None,
) -> DemoInjectionResponse:
    if state is None:
        return DemoInjectionResponse(
            injection_id=None,
            status="idle",
            requested_at_utc=None,
            expires_at_utc=None,
            started_at_utc=None,
            stopped_at_utc=None,
            duration_seconds=None,
            first_sample_utc=None,
            cpu_deviation_pct=None,
            samples_injected=0,
            last_sample_utc=None,
        )
    status = state["status"]
    if (
        status in ("pending", "active")
        and state["expires_at_utc"] <= datetime.now(timezone.utc).isoformat()
    ):
        status = "expired" if status == "pending" else "completed"
    return DemoInjectionResponse(
        injection_id=state["injection_id"],
        status=status,
        requested_at_utc=state["requested_at_utc"],
        expires_at_utc=state["expires_at_utc"],
        started_at_utc=state["started_at_utc"],
        stopped_at_utc=state["stopped_at_utc"],
        duration_seconds=state["duration_simulated_seconds"],
        first_sample_utc=state["first_sample_utc"],
        cpu_deviation_pct=state["cpu_deviation_pct"],
        samples_injected=state["samples_injected"],
        last_sample_utc=state["last_sample_utc"],
    )


def _metric_injection_response(
    state: dict[str, Any] | None,
) -> MetricDemoInjectionResponse:
    if state is None:
        return MetricDemoInjectionResponse(
            injection_id=None,
            status="idle",
            requested_at_utc=None,
            scheduled_start_utc=None,
            started_at_utc=None,
            stopped_at_utc=None,
            duration_seconds=None,
            actual_duration_seconds=0,
            metric_targets={},
            samples_injected=0,
            metric_sample_counts={},
            first_sample_utc=None,
            last_sample_utc=None,
            execution_error=None,
        )
    return MetricDemoInjectionResponse(
        injection_id=state["injection_id"],
        status=state["status"],
        requested_at_utc=state["requested_at_utc"],
        scheduled_start_utc=state["scheduled_start_utc"],
        started_at_utc=state["started_at_utc"],
        stopped_at_utc=state["stopped_at_utc"],
        duration_seconds=state["duration_seconds"],
        actual_duration_seconds=state["actual_duration_seconds"],
        metric_targets=state["metric_targets"],
        samples_injected=state["samples_injected"],
        metric_sample_counts=state["metric_sample_counts"],
        first_sample_utc=state["first_sample_utc"],
        last_sample_utc=state["last_sample_utc"],
        execution_error=state["execution_error"],
    )


def _require_worker_database(database_path: Path) -> None:
    if not database_path.is_file():
        raise HTTPException(
            status_code=503,
            detail="Demo injection is unavailable; start or restart the telemetry worker.",
        )


def _historical_dataset_path(dataset_path: str | Path | None) -> Path:
    load_dotenv()
    configured_path = dataset_path or os.getenv(
        "HISTORICAL_DATASET_PATH", "data/reference_v2/samples.csv"
    )
    return Path(configured_path)


@contextmanager
def _readonly_connection(database_path: Path) -> Iterator[sqlite3.Connection]:
    if not database_path.is_file():
        raise HTTPException(status_code=503, detail="Telemetry database is unavailable.")

    connection: sqlite3.Connection | None = None
    try:
        uri = f"{database_path.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        yield connection
    except sqlite3.Error as error:
        raise HTTPException(
            status_code=503, detail="Telemetry database could not be read."
        ) from error
    finally:
        if connection is not None:
            connection.close()


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    table_exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    if table_exists is None:
        raise HTTPException(
            status_code=503,
            detail=f"Telemetry database is missing the required {table} table.",
        )
    return {
        row["name"] for row in connection.execute(f'PRAGMA table_info("{table}")')
    }


def _require_columns(
    connection: sqlite3.Connection, table: str, required: set[str]
) -> set[str]:
    columns = _table_columns(connection, table)
    if not required.issubset(columns):
        raise HTTPException(
            status_code=503,
            detail=f"Telemetry database has an unsupported {table} schema.",
        )
    return columns


@contextmanager
def _postgres_readonly_connection(
    dsn: str | None, schema: str
) -> Iterator[psycopg.Connection]:
    if not dsn or not dsn.strip():
        raise HTTPException(
            status_code=503,
            detail=f"PostgreSQL read backend requires {POSTGRES_DSN_ENV}.",
        )

    connection: psycopg.Connection | None = None
    try:
        connection = psycopg.connect(dsn, row_factory=dict_row)
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute(
                sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(
                    sql.Identifier(schema)
                )
            )
            yield connection
    except psycopg.Error:
        raise HTTPException(
            status_code=503,
            detail="PostgreSQL telemetry database could not be read.",
        ) from None
    finally:
        if connection is not None:
            connection.close()


def _postgres_table_columns(
    connection: psycopg.Connection, schema: str, table: str
) -> set[str]:
    rows = connection.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        """,
        (schema, table),
    ).fetchall()
    if not rows:
        raise HTTPException(
            status_code=503,
            detail=f"Telemetry database is missing the required {table} table.",
        )
    return {row["column_name"] for row in rows}


def _require_postgres_columns(
    connection: psycopg.Connection,
    schema: str,
    table: str,
    required: set[str],
) -> set[str]:
    columns = _postgres_table_columns(connection, schema, table)
    if not required.issubset(columns):
        raise HTTPException(
            status_code=503,
            detail=f"Telemetry database has an unsupported {table} schema.",
        )
    return columns


def _utc_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _phase11_18_graph_data(
    database_path: Path, range_hours: int
) -> dict[str, Any]:
    store = live_database_path(database_path)
    if not store.is_file():
        decision_columns: set[str] = set()
        latest_timestamp = None
        decision_rows: list[sqlite3.Row] = []
    else:
        try:
            with sqlite3.connect(
                f"{store.resolve().as_uri()}?mode=ro", uri=True, timeout=5
            ) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only = ON")
                table_exists = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='phase11_18_live_decisions'"
                ).fetchone()
                decision_columns = (
                    {
                        row["name"]
                        for row in connection.execute(
                            "PRAGMA table_info(phase11_18_live_decisions)"
                        )
                    }
                    if table_exists
                    else set()
                )
                if table_exists and not {
                    "evaluation_timestamp_utc",
                    "metric",
                    "status",
                }.issubset(decision_columns):
                    raise HTTPException(
                        status_code=503,
                        detail="Phase 11.18 sidecar has an unsupported decision schema.",
                    )
                latest_row = (
                    connection.execute(
                        "SELECT MAX(evaluation_timestamp_utc) "
                        "FROM phase11_18_live_decisions"
                    ).fetchone()
                    if table_exists
                    else None
                )
                latest_timestamp = latest_row[0] if latest_row else None
                decision_rows = []
                if latest_timestamp is not None:
                    try:
                        latest = _utc_datetime(latest_timestamp)
                    except (TypeError, ValueError) as error:
                        raise HTTPException(
                            status_code=503,
                            detail="Phase 11.18 sidecar contains an invalid evaluation timestamp.",
                        ) from error
                    range_end = latest.replace(second=0, microsecond=0) + timedelta(
                        minutes=1
                    )
                    range_start = range_end - timedelta(hours=range_hours)
                    start_text = range_start.isoformat()
                    end_text = range_end.isoformat()
                    maximum_rows = (
                        range_hours
                        * 60
                        * PHASE11_18_EVALUATIONS_PER_MINUTE
                        * 3
                        + 3
                    )
                    row_count = connection.execute(
                        """
                        SELECT COUNT(*) FROM phase11_18_live_decisions
                        WHERE evaluation_timestamp_utc >= ?
                          AND evaluation_timestamp_utc < ?
                        """,
                        (start_text, end_text),
                    ).fetchone()[0]
                    if row_count > maximum_rows:
                        raise HTTPException(
                            status_code=503,
                            detail=(
                                "Phase 11.18 decision density exceeds the bounded "
                                "graph query limit for this range."
                            ),
                        )
                    readiness_column = (
                        "readiness_state"
                        if "readiness_state" in decision_columns
                        else "NULL AS readiness_state"
                    )
                    decision_rows = connection.execute(
                        f"""
                        SELECT evaluation_timestamp_utc, metric, status,
                               {readiness_column}
                        FROM phase11_18_live_decisions
                        WHERE evaluation_timestamp_utc >= ?
                          AND evaluation_timestamp_utc < ?
                        ORDER BY evaluation_timestamp_utc, metric
                        """,
                        (start_text, end_text),
                    ).fetchall()
                else:
                    latest = None
        except sqlite3.Error as error:
            raise HTTPException(
                status_code=503,
                detail="Phase 11.18 sidecar could not be read.",
            ) from error

    if latest_timestamp is None:
        with _readonly_connection(database_path) as connection:
            _require_columns(connection, "telemetry_samples", TELEMETRY_COLUMNS)
            sample_timestamp = connection.execute(
                "SELECT MAX(timestamp_utc) FROM telemetry_samples"
            ).fetchone()[0]
        if sample_timestamp is not None:
            try:
                latest = _utc_datetime(sample_timestamp)
            except (TypeError, ValueError) as error:
                raise HTTPException(
                    status_code=503,
                    detail="Telemetry database contains an invalid sample timestamp.",
                ) from error
        else:
            latest = datetime.now(timezone.utc)
        range_end = latest.replace(second=0, microsecond=0) + timedelta(minutes=1)
        range_start = range_end - timedelta(hours=range_hours)

    minute_count = range_hours * 60
    metrics: dict[str, list[dict[str, Any]]] = {
        metric: [
            {
                "timestamp_utc": (range_start + timedelta(minutes=index)).isoformat(),
                "evaluations": 0,
                "ready_evaluations": 0,
                "insufficient_evaluations": 0,
                "high_count": 0,
                "low_count": 0,
                "state": "NO_EVALUATIONS",
            }
            for index in range(minute_count)
        ]
        for metric in ("cpu", "ram", "tps")
    }
    detections: list[dict[str, str]] = []
    for row in decision_rows:
        metric = row["metric"]
        if metric not in metrics:
            continue
        try:
            evaluation_time = _utc_datetime(row["evaluation_timestamp_utc"])
        except (TypeError, ValueError) as error:
            raise HTTPException(
                status_code=503,
                detail="Phase 11.18 sidecar contains an invalid evaluation timestamp.",
            ) from error
        minute_index = int((evaluation_time - range_start).total_seconds() // 60)
        if not 0 <= minute_index < minute_count:
            continue
        point = metrics[metric][minute_index]
        point["evaluations"] += 1
        status = row["status"]
        readiness = row["readiness_state"]
        if status == "HIGH_ANOMALY":
            point["high_count"] += 1
            detections.append(
                {
                    "timestamp_utc": evaluation_time.isoformat(),
                    "metric": metric,
                    "detector": "PHASE 11.18",
                    "status": status,
                }
            )
        elif status == "LOW_ANOMALY":
            point["low_count"] += 1
            detections.append(
                {
                    "timestamp_utc": evaluation_time.isoformat(),
                    "metric": metric,
                    "detector": "PHASE 11.18",
                    "status": status,
                }
            )
        if readiness == "INSUFFICIENT_DATA" or (
            readiness is None and status == "INSUFFICIENT_DATA"
        ):
            point["insufficient_evaluations"] += 1
        else:
            point["ready_evaluations"] += 1
    for metric_points in metrics.values():
        for point in metric_points:
            if point["evaluations"] == 0:
                point["state"] = "NO_EVALUATIONS"
            elif point["ready_evaluations"] == 0:
                point["state"] = "INSUFFICIENT_DATA"
            elif point["insufficient_evaluations"] > 0:
                point["state"] = "MIXED"
            else:
                point["state"] = "EVALUATED"

    ground_truth: dict[tuple[str, str], str] = {}
    with _readonly_connection(database_path) as connection:
        _require_columns(connection, "telemetry_samples", TELEMETRY_COLUMNS)
        injection_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='metric_demo_injections'"
        ).fetchone()
        injection_columns = (
            _table_columns(connection, "metric_demo_injections")
            if injection_table
            else set()
        )
        has_injection_metadata = {
            "injection_id",
            "metric_targets_json",
            "first_sample_utc",
        }.issubset(injection_columns)
        if has_injection_metadata:
            injections = connection.execute(
                """
                SELECT injection_id, metric_targets_json, first_sample_utc
                FROM metric_demo_injections
                WHERE first_sample_utc >= ? AND first_sample_utc < ?
                """,
                (range_start.isoformat(), range_end.isoformat()),
            ).fetchall()
            for injection in injections:
                try:
                    targets = json.loads(injection["metric_targets_json"])
                except (json.JSONDecodeError, TypeError) as error:
                    raise HTTPException(
                        status_code=503,
                        detail="Stored metric injection targets are invalid.",
                    ) from error
                if not isinstance(targets, dict):
                    continue
                for metric in ("cpu", "ram", "tps"):
                    if metric in targets:
                        try:
                            onset = _utc_datetime(
                                injection["first_sample_utc"]
                            ).isoformat()
                        except (TypeError, ValueError) as error:
                            raise HTTPException(
                                status_code=503,
                                detail="Stored metric injection has an invalid onset timestamp.",
                            ) from error
                        ground_truth[(injection["injection_id"], metric)] = onset
            has_legacy_injections = connection.execute(
                """
                SELECT 1 FROM metric_demo_injections
                WHERE first_sample_utc IS NULL LIMIT 1
                """
            ).fetchone()
        else:
            has_legacy_injections = True
        if not ground_truth and has_legacy_injections:
            sample_rows = connection.execute(
                """
                SELECT timestamp_utc, workload_context_json
                FROM telemetry_samples
                WHERE timestamp_utc >= ? AND timestamp_utc < ?
                ORDER BY timestamp_utc
                """,
                (
                    (
                        range_start
                        - timedelta(seconds=MAX_METRIC_DEMO_INJECTION_SECONDS)
                    ).isoformat(),
                    range_end.isoformat(),
                ),
            ).fetchall()
            for row in sample_rows:
                try:
                    context = json.loads(row["workload_context_json"])
                    injection_id = context.get("demo_injection_id")
                    targets = json.loads(
                        context.get("demo_injection_metrics", "{}")
                    )
                except (AttributeError, json.JSONDecodeError, TypeError) as error:
                    raise HTTPException(
                        status_code=503,
                        detail="Telemetry contains invalid metric injection metadata.",
                    ) from error
                if not isinstance(targets, dict):
                    continue
                for metric in ("cpu", "ram", "tps"):
                    if metric in targets:
                        key = (str(injection_id or row["timestamp_utc"]), metric)
                        try:
                            onset = _utc_datetime(row["timestamp_utc"]).isoformat()
                        except (TypeError, ValueError) as error:
                            raise HTTPException(
                                status_code=503,
                                detail="Telemetry contains an invalid injection onset timestamp.",
                            ) from error
                        ground_truth.setdefault(key, onset)

    return {
        "timezone": "Asia/Kolkata",
        "range_hours": range_hours,
        "range_start_utc": range_start.isoformat(),
        "range_end_utc": range_end.isoformat(),
        "metrics": metrics,
        "markers": {
            "detections": detections,
            "ground_truth": [
                {
                    "timestamp_utc": timestamp,
                    "metric": metric,
                    "label": "ground truth",
                }
                for (injection_id, metric), timestamp in sorted(ground_truth.items())
                if range_start <= _utc_datetime(timestamp) < range_end
            ],
        },
    }


def create_app(
    database_path: str | Path | None = None,
    *,
    reference_dataset_path: str | Path | None = None,
    history_clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    """Create an API instance without initializing or modifying its database."""
    app = FastAPI(
        title="Ariviti NSE_SIM Telemetry API",
        description=(
            "Read-only persisted synthetic telemetry and detector alerts, with "
            "an isolated synthetic historical reference view and loopback-only "
            "demo injection controls."
        ),
        version="3.5.0",
    )
    dashboard_directory = Path(__file__).resolve().parent.parent / "dashboard"
    app.mount(
        "/dashboard",
        StaticFiles(directory=dashboard_directory, html=True),
        name="dashboard",
    )
    config = load_config()
    resolved_database_path = (
        Path(database_path)
        if database_path is not None
        else Path(config.active_database_path)
    )
    simulation_speed = config.simulation_speed
    read_backend = os.environ.get(READ_BACKEND_ENV, "sqlite").strip().lower()
    if read_backend not in {"sqlite", "postgres"}:
        raise ValueError(f"{READ_BACKEND_ENV} must be 'sqlite' or 'postgres'.")
    postgres_dsn = os.environ.get(POSTGRES_DSN_ENV)
    postgres_schema = os.environ.get(
        POSTGRES_SCHEMA_ENV, DEFAULT_POSTGRES_SCHEMA
    )
    mirror_enabled = postgres_write_enabled()
    write_backend = write_backend_mode()
    if read_backend == "postgres":
        _validate_schema_name(postgres_schema)
    disposable_fixture_mode = (
        os.environ.get("PHASE11_14_DISPOSABLE_FIXTURE", "").strip() == "1"
    )
    if disposable_fixture_mode:
        if not resolved_database_path.is_file():
            raise ValueError(
                "Disposable fixture mode requires an existing fixture database."
            )
        with _readonly_connection(resolved_database_path) as connection:
            fixture_tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        if not {
            "historical_dataset_metadata",
            "phase11_14_disposable_fixture",
        }.issubset(fixture_tables):
            raise ValueError(
                "Disposable fixture mode requires the Phase 11.14 fixture marker."
            )
    run_mode = (
        "DISPOSABLE TEST FIXTURE"
        if disposable_fixture_mode
        else "REAL-TIME"
        if simulation_speed == 1
        else "ACCELERATED SIMULATION"
    )
    resolved_reference_path = _historical_dataset_path(reference_dataset_path)
    historical_dataset_name = resolved_reference_path.parent.name
    clock = history_clock or (lambda: datetime.now(timezone.utc))

    @app.get(
        "/api/health",
        response_model=HealthResponse,
        response_model_exclude_none=True,
    )
    def health() -> HealthResponse:
        try:
            if read_backend == "postgres":
                with _postgres_readonly_connection(
                    postgres_dsn, postgres_schema
                ) as connection:
                    _require_postgres_columns(
                        connection,
                        postgres_schema,
                        "telemetry_samples",
                        TELEMETRY_COLUMNS,
                    )
                    _require_postgres_columns(
                        connection,
                        postgres_schema,
                        "anomaly_events",
                        ANOMALY_COLUMNS,
                    )
            else:
                with _readonly_connection(resolved_database_path) as connection:
                    _require_columns(connection, "telemetry_samples", TELEMETRY_COLUMNS)
                    _require_columns(connection, "anomaly_events", ANOMALY_COLUMNS)
        except HTTPException:
            if read_backend == "postgres" and write_backend != "postgres-primary":
                raise
            outbox_depth = (
                postgres_primary_outbox_depth(resolved_database_path)
                if write_backend == "postgres-primary"
                else None
            )
            degraded = True
            return HealthResponse(
                status="degraded",
                database_available=False,
                synthetic_label="NSE_SIM",
                mode=run_mode,
                simulation_speed=simulation_speed,
                postgres_mirror_failures=(
                    postgres_mirror_failure_count() if mirror_enabled else None
                ),
                write_mode=write_backend,
                outbox_depth=outbox_depth,
                degraded=degraded,
            )
        outbox_depth = (
            postgres_primary_outbox_depth(resolved_database_path)
            if write_backend == "postgres-primary"
            else None
        )
        degraded = (
            postgres_primary_degraded(resolved_database_path)
            if write_backend == "postgres-primary"
            else False
        )
        return HealthResponse(
            status="degraded" if degraded else "ok",
            database_available=True,
            synthetic_label="NSE_SIM",
            mode=run_mode,
            simulation_speed=simulation_speed,
            postgres_mirror_failures=(
                postgres_mirror_failure_count() if mirror_enabled else None
            ),
            write_mode=write_backend,
            outbox_depth=outbox_depth,
            degraded=degraded,
        )

    @app.get("/api/telemetry", response_model=TelemetryResponse)
    def recent_telemetry(
        limit: int = Query(default=100, ge=1, le=MAX_QUERY_LIMIT),
    ) -> TelemetryResponse:
        if read_backend == "postgres":
            with _postgres_readonly_connection(
                postgres_dsn, postgres_schema
            ) as connection:
                _require_postgres_columns(
                    connection,
                    postgres_schema,
                    "telemetry_samples",
                    TELEMETRY_COLUMNS,
                )
                rows = connection.execute(
                    """
                    SELECT timestamp_utc, source_label, cpu_utilization_pct,
                           ram_utilization_pct, transaction_throughput_tps,
                           workload_context_json
                    FROM telemetry_samples
                    ORDER BY timestamp_utc DESC
                    LIMIT %s
                    """,
                    (limit,),
                ).fetchall()
        else:
            with _readonly_connection(resolved_database_path) as connection:
                _require_columns(connection, "telemetry_samples", TELEMETRY_COLUMNS)
                rows = connection.execute(
                    """
                    SELECT timestamp_utc, source_label, cpu_utilization_pct,
                           ram_utilization_pct, transaction_throughput_tps,
                           workload_context_json
                    FROM telemetry_samples
                    ORDER BY timestamp_utc DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        items = [
            TelemetrySampleResponse(
                timestamp_utc=row["timestamp_utc"],
                source_label=row["source_label"],
                cpu_utilization_pct=row["cpu_utilization_pct"],
                ram_utilization_pct=row["ram_utilization_pct"],
                transaction_throughput_tps=row["transaction_throughput_tps"],
                workload_context=json.loads(row["workload_context_json"]),
            )
            for row in rows
        ]
        return TelemetryResponse(count=len(items), items=items)

    @app.get("/api/telemetry/15m", response_model=Anomaly15mListResponse)
    def recent_15m_analysis(
        limit: int = Query(default=100, ge=1, le=MAX_QUERY_LIMIT),
        trading_date: date | None = None,
        session: Literal["opening", "active_trading", "closing"] | None = None,
        status: Literal[
            "NORMAL",
            "ANOMALOUS",
            "HIGH_ANOMALY",
            "LOW_ANOMALY",
            "INSUFFICIENT_DATA",
            "WARMING_UP",
            "PENDING_CONFIGURATION",
        ] | None = None,
    ) -> Anomaly15mListResponse:
        with _readonly_connection(resolved_database_path) as connection:
            _require_columns(
                connection, "telemetry_buckets_15m", BUCKET_ANALYSIS_15M_COLUMNS
            )
            _require_columns(
                connection,
                "cpu_bucket_baselines_15m",
                CPU_BUCKET_BASELINE_15M_COLUMNS,
            )
            _require_columns(
                connection,
                "official_bucket_decisions_15m",
                OFFICIAL_BUCKET_DECISION_COLUMNS,
            )
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if (
                "historical_dataset_metadata" in tables
                and "simulation_mode_metadata" in tables
            ):
                raise HTTPException(
                    status_code=503,
                    detail="Telemetry database has conflicting data-origin markers.",
                )
            if "historical_dataset_metadata" in tables:
                data_origin = "historical_synthetic"
            elif "simulation_mode_metadata" in tables:
                data_origin = "accelerated_simulation"
            else:
                data_origin = "live"
            filters = ["bucket.data_origin = ?"]
            parameters: list[Any] = [data_origin]
            if trading_date is not None:
                filters.append("bucket.trading_date = ?")
                parameters.append(trading_date.isoformat())
            if session is not None:
                filters.append("bucket.session_phase = ?")
                parameters.append(session)
            metric_decisions_available = "metric_bucket_decisions_15m" in tables
            if status in ("HIGH_ANOMALY", "LOW_ANOMALY"):
                if metric_decisions_available:
                    filters.append(
                        """
                        EXISTS (
                            SELECT 1 FROM metric_bucket_decisions_15m AS metric_filter
                            WHERE metric_filter.data_origin = bucket.data_origin
                              AND metric_filter.bucket_start_utc =
                                  bucket.bucket_start_utc
                              AND metric_filter.status = ?
                        )
                        """
                    )
                    parameters.append(status)
                else:
                    filters.append("1 = 0")
            elif status == "ANOMALOUS" and metric_decisions_available:
                filters.append(
                    """
                    (
                        decision.status = ?
                        OR EXISTS (
                            SELECT 1 FROM metric_bucket_decisions_15m AS metric_filter
                            WHERE metric_filter.data_origin = bucket.data_origin
                              AND metric_filter.bucket_start_utc =
                                  bucket.bucket_start_utc
                              AND metric_filter.status IN (
                                  'HIGH_ANOMALY', 'LOW_ANOMALY'
                              )
                        )
                    )
                    """
                )
                parameters.append(status)
            elif status is not None:
                filters.append("decision.status = ?")
                parameters.append(status)
            parameters.append(limit)
            rows = connection.execute(
                f"""
                WITH latest_decision AS (
                    SELECT *,
                           ROW_NUMBER() OVER (
                               PARTITION BY data_origin, bucket_start_utc
                               ORDER BY decided_at_utc DESC, scoring_version DESC
                           ) AS version_rank
                    FROM official_bucket_decisions_15m
                )
                SELECT bucket.data_origin, bucket.bucket_start_utc,
                       bucket.bucket_end_utc, bucket.session_phase,
                       bucket.slot_start_local, bucket.sample_count,
                       bucket.expected_sample_count, bucket.coverage_pct,
                       bucket.invalid_count, bucket.duplicate_second_count,
                       bucket.cpu_mean_pct, bucket.cpu_median_pct,
                       bucket.cpu_max_pct, bucket.cpu_mad_pct,
                       bucket.ram_mean_pct, bucket.throughput_mean_tps,
                       bucket.is_contaminated,
                       baseline.readiness_state,
                       baseline.selected_bucket_count,
                       baseline.candidate_trading_days_searched,
                       baseline.cpu_median_pct AS baseline_cpu_median_pct,
                       baseline.cpu_mad_pct AS baseline_cpu_mad_pct,
                       baseline.selected_bucket_starts_json,
                       baseline.explanation AS baseline_explanation,
                       baseline.computed_at_utc,
                       decision.readiness_state AS decision_readiness_state,
                       decision.status AS decision_status,
                       decision.scoring_version, decision.score,
                       decision.score_threshold,
                       decision.baseline_median_pct AS decision_baseline_median_pct,
                       decision.baseline_mad_pct AS decision_baseline_mad_pct,
                       decision.robust_scale_pct,
                       decision.cpu_deviation_pct,
                       decision.expected_lower_pct,
                       decision.expected_upper_pct,
                       decision.target_cpu_mean_pct AS decision_target_cpu_mean_pct,
                       decision.target_cpu_median_pct AS decision_target_cpu_median_pct,
                       decision.target_cpu_max_pct AS decision_target_cpu_max_pct,
                       decision.high_utilization_pct,
                       decision.decision_reason, decision.decided_at_utc
                FROM telemetry_buckets_15m AS bucket
                JOIN cpu_bucket_baselines_15m AS baseline
                  ON baseline.data_origin = bucket.data_origin
                 AND baseline.target_bucket_start_utc = bucket.bucket_start_utc
                JOIN latest_decision AS decision
                  ON decision.data_origin = bucket.data_origin
                 AND decision.bucket_start_utc = bucket.bucket_start_utc
                 AND decision.version_rank = 1
                WHERE {" AND ".join(filters)}
                ORDER BY bucket.bucket_end_utc DESC
                LIMIT ?
                """,
                parameters,
            ).fetchall()
            metric_decisions_by_bucket: dict[
                str, dict[str, MetricDecisionResponse]
            ] = {}
            if metric_decisions_available and rows:
                starts = [row["bucket_start_utc"] for row in rows]
                placeholders = ",".join("?" for _ in starts)
                metric_rows = connection.execute(
                    f"""
                    SELECT * FROM (
                        SELECT *, ROW_NUMBER() OVER (
                            PARTITION BY data_origin, bucket_start_utc, metric
                            ORDER BY decided_at_utc DESC, scoring_version DESC
                        ) AS version_rank
                        FROM metric_bucket_decisions_15m
                        WHERE data_origin = ? AND bucket_start_utc IN ({placeholders})
                    ) WHERE version_rank = 1
                    """,
                    (data_origin, *starts),
                ).fetchall()
                for metric_row in metric_rows:
                    metric_decisions_by_bucket.setdefault(
                        metric_row["bucket_start_utc"], {}
                    )[metric_row["metric"]] = MetricDecisionResponse(
                        status=metric_row["status"],
                        readiness_state=metric_row["readiness_state"],
                        target_median=metric_row["target_median"],
                        baseline_median=metric_row["baseline_median"],
                        baseline_mad=metric_row["baseline_mad"],
                        robust_scale=metric_row["robust_scale"],
                        high_score=metric_row["high_score"],
                        low_score=metric_row["low_score"],
                        score=metric_row["score"],
                        score_threshold=metric_row["score_threshold"],
                        expected_lower=metric_row["expected_lower"],
                        expected_upper=metric_row["expected_upper"],
                        baseline_bucket_count=metric_row["selected_bucket_count"],
                        baseline_search_trading_days=(
                            metric_row["candidate_trading_days_searched"]
                        ),
                        consecutive_anomaly_count=(
                            metric_row["consecutive_anomaly_count"]
                        ),
                        consecutive_anomaly_duration_seconds=(
                            metric_row["consecutive_anomaly_duration_seconds"]
                        ),
                        explanation=metric_row["decision_reason"],
                    )
        return Anomaly15mListResponse(
            count=len(rows),
            items=[
                Anomaly15mResponse(
                    target_start_utc=row["bucket_start_utc"],
                    target_end_utc=row["bucket_end_utc"],
                    target_start_ist=datetime.fromisoformat(
                        row["bucket_start_utc"]
                    ).astimezone(INDIA_TIMEZONE).isoformat(),
                    target_end_ist=datetime.fromisoformat(
                        row["bucket_end_utc"]
                    ).astimezone(INDIA_TIMEZONE).isoformat(),
                    session_label=row["session_phase"],
                    data_origin=row["data_origin"],
                    slot_start_local=row["slot_start_local"],
                    target_sample_count=row["sample_count"],
                    target_expected_sample_count=row["expected_sample_count"],
                    target_coverage_pct=row["coverage_pct"],
                    target_cpu_mean_pct=row["decision_target_cpu_mean_pct"],
                    target_cpu_median_pct=row["decision_target_cpu_median_pct"],
                    target_cpu_max_pct=row["decision_target_cpu_max_pct"],
                    target_cpu_mad_pct=row["cpu_mad_pct"],
                    target_high_utilization_pct=row["high_utilization_pct"],
                    target_ram_mean_pct=row["ram_mean_pct"],
                    target_throughput_mean_tps=row["throughput_mean_tps"],
                    baseline_bucket_count=row["selected_bucket_count"],
                    baseline_search_trading_days=(
                        row["candidate_trading_days_searched"]
                    ),
                    baseline_cpu_median_pct=row["baseline_cpu_median_pct"],
                    baseline_cpu_mad_pct=row["baseline_cpu_mad_pct"],
                    baseline_robust_scale_pct=row["robust_scale_pct"],
                    expected_cpu_lower_pct=row["expected_lower_pct"],
                    expected_cpu_upper_pct=row["expected_upper_pct"],
                    cpu_deviation_pct=row["cpu_deviation_pct"],
                    anomaly_score=row["score"],
                    score_threshold=row["score_threshold"],
                    scoring_version=row["scoring_version"],
                    baseline_bucket_starts_utc=json.loads(
                        row["selected_bucket_starts_json"]
                    ),
                    readiness_state=row["decision_readiness_state"],
                    official_decision_status=row["decision_status"],
                    status=row["decision_status"],
                    explanation=row["decision_reason"],
                    analysis_timestamp_utc=row["decided_at_utc"],
                    target_invalid_count=row["invalid_count"],
                    target_duplicate_second_count=row[
                        "duplicate_second_count"
                    ],
                    reference_contaminated=bool(row["is_contaminated"]),
                    target_contaminated=bool(row["is_contaminated"]),
                    metric_decisions=metric_decisions_by_bucket.get(
                        row["bucket_start_utc"], {}
                    ),
                )
                for row in rows
            ],
        )

    @app.get("/api/experimental/15m")
    def experimental_15m_results(
        limit: int = Query(default=20, ge=1, le=MAX_QUERY_LIMIT),
    ) -> dict[str, Any]:
        try:
            return read_shadow_results(resolved_database_path, limit=limit)
        except (OSError, sqlite3.Error, RuntimeError, ValueError) as error:
            raise HTTPException(
                status_code=503,
                detail=f"Experimental shadow results are unavailable: {error}",
            ) from error

    @app.get("/api/experimental/live")
    def experimental_live_results() -> dict[str, Any]:
        try:
            phase11_18 = read_live_results(resolved_database_path)
        except (OSError, sqlite3.Error, RuntimeError, ValueError) as error:
            raise HTTPException(
                status_code=503,
                detail=f"Live experimental detector results are unavailable: {error}",
            ) from error
        return {
            "status": phase11_18["status"],
            "readiness_state": phase11_18["readiness_state"],
            "primary_model": phase11_18["label"],
            "sample_source": "Same persisted synthetic telemetry stream; model windows differ.",
            "phase11_18": phase11_18,
            "phase11_10_isolation_forest": None,
            "comparison_bucket_kind": "NONE",
            "historical_comparison_endpoint": "/api/experimental/15m",
            "comparison_window_note": (
                "Phase 11.18 uses a live 60-second window updated every 15 seconds. "
                "Phase 11.10 and Isolation Forest must be read from an injection-scoped "
                "completed bucket at /api/demo/metric-injection/monitor."
            ),
        }

    @app.get("/api/experimental/live/anomaly-graphs")
    def phase11_18_anomaly_graphs(
        range_hours: int = Query(default=24, ge=1, le=MAX_PHASE11_18_GRAPH_HOURS),
    ) -> dict[str, Any]:
        return _phase11_18_graph_data(resolved_database_path, range_hours)

    @app.get("/api/experimental/evaluation")
    def experimental_evaluation_results() -> dict[str, Any]:
        evaluation_path = (
            Path(__file__).resolve().parent.parent
            / "reports"
            / "phase11_16_model_comparison.json"
        )
        try:
            return json.loads(evaluation_path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise HTTPException(
                status_code=404,
                detail="No Phase 11.16 demo evaluation has been generated.",
            ) from error
        except (OSError, json.JSONDecodeError) as error:
            raise HTTPException(
                status_code=503,
                detail=f"Phase 11.16 evaluation report is unavailable: {error}",
            ) from error

    @app.get(
        "/api/telemetry/early-warnings",
        response_model=EarlyWarningListResponse,
    )
    def recent_early_warnings(
        limit: int = Query(default=100, ge=1, le=MAX_QUERY_LIMIT),
        trading_date: date | None = None,
        session: Literal["opening", "active_trading", "closing"] | None = None,
    ) -> EarlyWarningListResponse:
        process_completed_short_windows(
            resolved_database_path,
            only_latest=True,
        )
        with _readonly_connection(resolved_database_path) as connection:
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if "short_window_decisions" not in tables:
                raise HTTPException(
                    status_code=503,
                    detail="Short-window detection schema is unavailable.",
                )
            origin = "live"
            if "historical_dataset_metadata" in tables:
                origin = "historical_synthetic"
            elif "simulation_mode_metadata" in tables:
                origin = "accelerated_simulation"
            filters = ["data_origin = ?"]
            parameters: list[Any] = [origin]
            if trading_date is not None:
                filters.append("trading_date = ?")
                parameters.append(trading_date.isoformat())
            if session is not None:
                filters.append("session_phase = ?")
                parameters.append(session)
            parameters.append(limit)
            rows = connection.execute(
                f"""
                SELECT metric, status, readiness_state, window_start_utc,
                       window_end_utc, trading_date, session_phase,
                       slot_start_local, sample_count, coverage_pct,
                       target_median, baseline_median, baseline_mad,
                       robust_scale, score, high_score, low_score,
                       score_threshold, selected_bucket_count, drift_confirmed,
                       explanation
                FROM short_window_decisions
                WHERE {" AND ".join(filters)}
                ORDER BY window_end_utc DESC, metric
                LIMIT ?
                """,
                parameters,
            ).fetchall()
        return EarlyWarningListResponse(
            count=len(rows),
            items=[
                EarlyWarningResponse(
                    metric=row["metric"],
                    status=row["status"],
                    readiness_state=row["readiness_state"],
                    window_start_utc=row["window_start_utc"],
                    window_end_utc=row["window_end_utc"],
                    trading_date=row["trading_date"],
                    session_phase=row["session_phase"],
                    slot_start_local=row["slot_start_local"],
                    sample_count=row["sample_count"],
                    coverage_pct=row["coverage_pct"],
                    target_median=row["target_median"],
                    baseline_median=row["baseline_median"],
                    baseline_mad=row["baseline_mad"],
                    robust_scale=row["robust_scale"],
                    score=row["score"],
                    high_score=row["high_score"],
                    low_score=row["low_score"],
                    score_threshold=row["score_threshold"],
                    selected_bucket_count=row["selected_bucket_count"],
                    drift_confirmed=bool(row["drift_confirmed"]),
                    explanation=row["explanation"],
                )
                for row in rows
            ],
        )

    @app.get("/api/history", response_model=HistoricalResponse)
    def historical_means(
        days: int = Query(
            default=7,
            ge=1,
            le=30,
            description="Historical window in days; only 7, 15, or 30 are supported.",
        ),
    ) -> HistoricalResponse:
        if days not in (7, 15, 30):
            raise HTTPException(
                status_code=422,
                detail="Historical window must be 7, 15, or 30 days.",
            )
        if not resolved_reference_path.is_file():
            raise HTTPException(
                status_code=503,
                detail=(
                    f"The isolated {historical_dataset_name} historical dataset "
                    "is unavailable."
                ),
            )
        try:
            now = clock()
            if now.tzinfo is None or now.utcoffset() is None:
                raise ValueError("history clock must return an aware datetime")
            end = now.astimezone(timezone.utc)
            start = end - timedelta(days=days)
            interval_seconds = 60
            expected_samples = math.ceil(
                (end - start).total_seconds() / interval_seconds
            )
            sample_count = 0
            totals = {"cpu": 0.0, "ram": 0.0, "throughput": 0.0}
            daily_totals: dict[str, dict[str, float | int]] = {}
            sample_timestamps: list[datetime] = []
            seen_sample_timestamps: set[datetime] = set()
            first_sample: datetime | None = None
            last_sample: datetime | None = None
            with resolved_reference_path.open(
                "r", encoding="utf-8", newline=""
            ) as dataset_file:
                reader = csv.DictReader(dataset_file)
                required = {
                    "timestamp_utc",
                    "source_label",
                    "cpu_utilization_pct",
                    "ram_utilization_pct",
                    "transaction_throughput_tps",
                }
                if reader.fieldnames is None or not required.issubset(
                    reader.fieldnames
                ):
                    raise ValueError("reference dataset has an unsupported CSV schema")
                for row in reader:
                    timestamp = datetime.fromisoformat(row["timestamp_utc"])
                    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                        raise ValueError("reference timestamp is not timezone-aware")
                    timestamp = timestamp.astimezone(timezone.utc)
                    cpu = float(row["cpu_utilization_pct"])
                    ram = float(row["ram_utilization_pct"])
                    throughput = int(row["transaction_throughput_tps"])
                    if (
                        row["source_label"] != "NSE_SIM"
                        or not 0 <= cpu <= 100
                        or not 0 <= ram <= 100
                        or throughput < 0
                    ):
                        raise ValueError("reference dataset contains invalid samples")
                    if not start <= timestamp < end:
                        continue
                    if timestamp in seen_sample_timestamps:
                        raise ValueError(
                            "reference dataset contains duplicate timestamps"
                        )
                    seen_sample_timestamps.add(timestamp)
                    sample_timestamps.append(timestamp)

                    sample_count += 1
                    totals["cpu"] += cpu
                    totals["ram"] += ram
                    totals["throughput"] += throughput
                    if first_sample is None or timestamp < first_sample:
                        first_sample = timestamp
                    if last_sample is None or timestamp > last_sample:
                        last_sample = timestamp
                    local_date = timestamp.astimezone(INDIA_TIMEZONE).date().isoformat()
                    daily = daily_totals.setdefault(
                        local_date,
                        {"count": 0, "cpu": 0.0, "ram": 0.0, "throughput": 0.0},
                    )
                    daily["count"] += 1
                    daily["cpu"] += cpu
                    daily["ram"] += ram
                    daily["throughput"] += throughput
        except HTTPException:
            raise
        except (OSError, csv.Error, KeyError, TypeError, ValueError) as error:
            raise HTTPException(
                status_code=503,
                detail=(
                    f"The {historical_dataset_name} historical dataset could "
                    "not be read."
                ),
            ) from error

        coverage_pct = min(100.0, sample_count / expected_samples * 100)
        ordered_sample_timestamps = sorted(sample_timestamps)
        complete = (
            sample_count > 0
            and first_sample is not None
            and last_sample is not None
            and first_sample - start <= timedelta(seconds=interval_seconds)
            and end - last_sample <= timedelta(seconds=interval_seconds)
            and sample_count == expected_samples
            and all(
                later - earlier == timedelta(seconds=interval_seconds)
                for earlier, later in zip(
                    ordered_sample_timestamps, ordered_sample_timestamps[1:]
                )
            )
            and coverage_pct >= 99
        )
        if sample_count == 0:
            status: Literal["complete", "partial", "empty"] = "empty"
        elif complete:
            status = "complete"
        else:
            status = "partial"

        daily_series = [
            HistoricalPointResponse(
                local_date=local_date,
                sample_count=int(values["count"]),
                cpu_mean_pct=values["cpu"] / values["count"],
                ram_mean_pct=values["ram"] / values["count"],
                throughput_mean_tps=values["throughput"] / values["count"],
            )
            for local_date, values in sorted(daily_totals.items())
        ]
        return HistoricalResponse(
            days=days,
            source=f"{historical_dataset_name} synthetic historical dataset",
            synthetic_label="NSE_SIM",
            aggregation=(
                "Overall values are sample-weighted arithmetic means of all "
                "records in [requested_start_utc, as_of_utc); chart points are "
                "arithmetic means grouped by Asia/Kolkata calendar day."
            ),
            units={
                "cpu_mean": "%",
                "ram_mean": "%",
                "throughput_mean": "transactions/second",
            },
            requested_start_utc=start.isoformat(),
            as_of_utc=end.isoformat(),
            status=status,
            coverage=HistoricalCoverageResponse(
                sample_count=sample_count,
                expected_sample_count=expected_samples,
                coverage_pct=round(coverage_pct, 3),
                first_sample_utc=(
                    first_sample.isoformat() if first_sample is not None else None
                ),
                last_sample_utc=(
                    last_sample.isoformat() if last_sample is not None else None
                ),
                complete=complete,
            ),
            means={
                key: totals[key] / sample_count if sample_count else None
                for key in ("cpu", "ram", "throughput")
            },
            daily_series=daily_series,
        )

    @app.get("/api/anomaly-events", response_model=AnomalyEventsResponse)
    def recent_anomaly_events(
        limit: int = Query(default=100, ge=1, le=MAX_QUERY_LIMIT),
    ) -> AnomalyEventsResponse:
        if read_backend == "postgres":
            with _postgres_readonly_connection(
                postgres_dsn, postgres_schema
            ) as connection:
                columns = _require_postgres_columns(
                    connection,
                    postgres_schema,
                    "anomaly_events",
                    ANOMALY_COLUMNS,
                )
                optional_fields = {
                    name: name if name in columns else f"NULL AS {name}"
                    for name in (
                        "last_timestamp_utc",
                        "closed_at_utc",
                        "workload_context_key",
                        "sample_count",
                        "max_anomaly_score",
                    )
                }
                order_column = (
                    "last_timestamp_utc"
                    if "last_timestamp_utc" in columns
                    else "timestamp_utc"
                )
                rows = connection.execute(
                    f"""
                    SELECT timestamp_utc, host_label, source_label, actual_cpu_pct,
                           expected_cpu_pct, dynamic_threshold_pct, anomaly_score,
                           severity, explanation, {optional_fields['last_timestamp_utc']},
                           {optional_fields['closed_at_utc']},
                           {optional_fields['workload_context_key']},
                           {optional_fields['sample_count']},
                           {optional_fields['max_anomaly_score']}
                    FROM anomaly_events
                    ORDER BY {order_column} DESC
                    LIMIT %s
                    """,
                    (limit,),
                ).fetchall()
        else:
            with _readonly_connection(resolved_database_path) as connection:
                columns = _require_columns(connection, "anomaly_events", ANOMALY_COLUMNS)
                optional_fields = {
                    name: name if name in columns else f"NULL AS {name}"
                    for name in (
                        "last_timestamp_utc",
                        "closed_at_utc",
                        "workload_context_key",
                        "sample_count",
                        "max_anomaly_score",
                    )
                }
                order_column = (
                    "last_timestamp_utc"
                    if "last_timestamp_utc" in columns
                    else "timestamp_utc"
                )
                rows = connection.execute(
                    f"""
                    SELECT timestamp_utc, host_label, source_label, actual_cpu_pct,
                           expected_cpu_pct, dynamic_threshold_pct, anomaly_score,
                           severity, explanation, {optional_fields['last_timestamp_utc']},
                           {optional_fields['closed_at_utc']},
                           {optional_fields['workload_context_key']},
                           {optional_fields['sample_count']},
                           {optional_fields['max_anomaly_score']}
                    FROM anomaly_events
                    ORDER BY {order_column} DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

        items = [
            AnomalyEventResponse(
                timestamp_utc=row["timestamp_utc"],
                last_timestamp_utc=row["last_timestamp_utc"],
                closed_at_utc=row["closed_at_utc"],
                status=(
                    None
                    if "closed_at_utc" not in columns
                    else "closed"
                    if row["closed_at_utc"] is not None
                    else "open"
                ),
                host_label=row["host_label"],
                source_label=row["source_label"],
                actual_cpu_pct=row["actual_cpu_pct"],
                expected_cpu_pct=row["expected_cpu_pct"],
                dynamic_threshold_pct=row["dynamic_threshold_pct"],
                anomaly_score=row["anomaly_score"],
                severity=row["severity"],
                explanation=row["explanation"],
                workload_context_key=row["workload_context_key"],
                sample_count=row["sample_count"],
                max_anomaly_score=row["max_anomaly_score"],
            )
            for row in rows
        ]
        return AnomalyEventsResponse(count=len(items), items=items)

    @app.get("/api/demo/injection", response_model=DemoInjectionResponse)
    def demo_injection_status(request: Request) -> DemoInjectionResponse:
        _require_local_demo_request(request)
        _require_worker_database(resolved_database_path)
        try:
            state = get_demo_injection_status(resolved_database_path)
        except sqlite3.Error as error:
            raise HTTPException(
                status_code=503,
                detail="Demo injection is unavailable; start or restart the telemetry worker.",
            ) from error
        return _injection_response(state)

    @app.post(
        "/api/demo/injection",
        response_model=DemoInjectionResponse,
        status_code=202,
    )
    def start_injection(
        payload: DemoInjectionRequest, request: Request
    ) -> DemoInjectionResponse:
        _require_local_demo_request(request)
        _require_worker_database(resolved_database_path)
        try:
            state = start_demo_injection(
                resolved_database_path,
                payload.duration_seconds,
                payload.cpu_deviation_pct,
            )
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except sqlite3.Error as error:
            raise HTTPException(
                status_code=503,
                detail="Demo injection is unavailable; start or restart the telemetry worker.",
            ) from error
        return _injection_response(state)

    @app.delete("/api/demo/injection", response_model=DemoInjectionResponse)
    def stop_injection(request: Request) -> DemoInjectionResponse:
        _require_local_demo_request(request)
        _require_worker_database(resolved_database_path)
        try:
            state = stop_demo_injection(resolved_database_path)
        except sqlite3.Error as error:
            raise HTTPException(
                status_code=503,
                detail="Demo injection is unavailable; start or restart the telemetry worker.",
            ) from error
        return _injection_response(state)

    @app.get(
        "/api/demo/metric-injection",
        response_model=MetricDemoInjectionResponse,
    )
    def metric_injection_status(request: Request) -> MetricDemoInjectionResponse:
        _require_local_demo_request(request)
        _require_worker_database(resolved_database_path)
        try:
            state = get_metric_demo_injection_status(resolved_database_path)
        except sqlite3.Error as error:
            raise HTTPException(
                status_code=503,
                detail="Metric injection is unavailable; start or restart the telemetry worker.",
            ) from error
        return _metric_injection_response(state)

    @app.get("/api/demo/metric-injection/monitor")
    def metric_injection_monitor(
        injection_id: str | None = Query(default=None, min_length=1, max_length=64),
    ) -> dict[str, Any]:
        _require_worker_database(resolved_database_path)
        try:
            injection = (
                get_metric_demo_injection_by_id(resolved_database_path, injection_id)
                if injection_id is not None
                else get_metric_demo_injection_status(resolved_database_path)
            )
            if injection is None:
                raise HTTPException(
                    status_code=404,
                    detail="No persisted metric injection matches this request.",
                )
            return build_injection_monitor(resolved_database_path, injection)
        except HTTPException:
            raise
        except (OSError, sqlite3.Error, RuntimeError, ValueError, KeyError) as error:
            raise HTTPException(
                status_code=503,
                detail=f"Injection monitor data is unavailable: {error}",
            ) from error

    @app.post(
        "/api/demo/metric-injection",
        response_model=MetricDemoInjectionResponse,
        status_code=202,
    )
    def start_metric_injection(
        payload: MetricDemoInjectionRequest, request: Request
    ) -> MetricDemoInjectionResponse:
        _require_local_demo_request(request)
        _require_worker_database(resolved_database_path)
        try:
            state = start_metric_demo_injection(
                resolved_database_path,
                payload.duration_seconds,
                {
                    metric: effect.model_dump()
                    for metric, effect in payload.metric_targets.items()
                },
                payload.scheduled_start_utc,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except sqlite3.Error as error:
            raise HTTPException(
                status_code=503,
                detail="Metric injection is unavailable; start or restart the telemetry worker.",
            ) from error
        return _metric_injection_response(state)

    @app.delete(
        "/api/demo/metric-injection",
        response_model=MetricDemoInjectionResponse,
    )
    def stop_metric_injection(request: Request) -> MetricDemoInjectionResponse:
        _require_local_demo_request(request)
        _require_worker_database(resolved_database_path)
        try:
            state = stop_metric_demo_injection(resolved_database_path)
        except sqlite3.Error as error:
            raise HTTPException(
                status_code=503,
                detail="Metric injection is unavailable; start or restart the telemetry worker.",
            ) from error
        return _metric_injection_response(state)

    return app


app = create_app()
