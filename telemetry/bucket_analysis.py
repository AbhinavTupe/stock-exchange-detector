"""Session-specific 15-minute bucket aggregation and historical CPU baselines."""

from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
import math
import sqlite3
import statistics
import csv
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from telemetry.bucket_scoring import (
    BucketScore,
    MetricBucketScore,
    MetricName,
    MetricScoringConfig,
    metric_scoring_configs_from_environment,
    scoring_config_from_environment,
    score_metric_bucket,
    score_cpu_bucket,
)

BUCKET_SECONDS = 15 * 60
EXPECTED_SAMPLES_PER_BUCKET = BUCKET_SECONDS
DEFAULT_MINIMUM_COVERAGE = 0.90
BASELINE_MINIMUM_BUCKETS = 7
BASELINE_LOOKBACK_STEPS = (7, 14, 28)
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
PENDING_SPECIAL_SESSION_DATES = frozenset({date(2026, 11, 8)})

SessionPhase = Literal["opening", "active_trading", "closing"]
DataOrigin = Literal["live", "historical_synthetic", "accelerated_simulation"]
ReadinessState = Literal["INSUFFICIENT_DATA", "WARMING_UP", "BASELINE_READY"]
_ORIGINS = {"live", "historical_synthetic", "accelerated_simulation"}


@dataclass(frozen=True)
class BucketIdentity:
    trading_date: str
    session_phase: SessionPhase
    slot_start_local: str
    bucket_start_utc: datetime
    bucket_end_utc: datetime


@dataclass(frozen=True)
class BucketSummary:
    data_origin: DataOrigin
    identity: BucketIdentity
    sample_count: int
    unique_second_count: int
    expected_sample_count: int
    coverage_pct: float
    invalid_count: int
    duplicate_second_count: int
    injected_sample_count: int
    cpu_mean_pct: float | None
    cpu_median_pct: float | None
    cpu_max_pct: float | None
    cpu_mad_pct: float | None
    ram_mean_pct: float | None
    throughput_mean_tps: float | None
    is_complete: bool
    is_contaminated: bool
    is_trading_day: bool
    eligible_for_baseline: bool
    aggregated_at_utc: str
    structural_invalid_count: int = 0
    cpu_valid_sample_count: int = 0
    ram_valid_sample_count: int = 0
    throughput_valid_sample_count: int = 0
    ram_median_pct: float | None = None
    throughput_median_tps: float | None = None


@dataclass(frozen=True)
class MetricHistoricalBaseline:
    metric: MetricName
    data_origin: DataOrigin
    target_bucket_start_utc: str
    readiness_state: ReadinessState
    selected_bucket_count: int
    candidate_trading_days_searched: int
    median: float | None
    mad: float | None
    selected_bucket_starts_utc: tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class MetricOfficialDecision:
    metric: MetricName
    score: MetricBucketScore
    baseline: MetricHistoricalBaseline
    consecutive_anomaly_count: int
    consecutive_anomaly_duration_seconds: int


@dataclass(frozen=True)
class HistoricalBaseline:
    data_origin: DataOrigin
    target_bucket_start_utc: str
    trading_date: str
    session_phase: SessionPhase
    slot_start_local: str
    readiness_state: ReadinessState
    selected_bucket_count: int
    candidate_trading_days_searched: int
    cpu_median_pct: float | None
    cpu_mad_pct: float | None
    selected_bucket_starts_utc: tuple[str, ...]
    explanation: str
    computed_at_utc: str


def _as_utc(value: datetime, description: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{description} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def classify_session_bucket(timestamp: datetime) -> BucketIdentity | None:
    """Map a timestamp to its half-open trading session and local 15-minute slot."""
    local = _as_utc(timestamp, "timestamp").astimezone(INDIA_TIMEZONE)
    if local.weekday() >= 5:
        return None

    minute_of_day = local.hour * 60 + local.minute
    if 9 * 60 + 15 <= minute_of_day < 10 * 60:
        phase: SessionPhase = "opening"
    elif 10 * 60 <= minute_of_day < 14 * 60 + 30:
        phase = "active_trading"
    elif 14 * 60 + 30 <= minute_of_day < 15 * 60 + 30:
        phase = "closing"
    else:
        return None

    slot_minute = minute_of_day - minute_of_day % 15
    local_start = local.replace(
        hour=slot_minute // 60,
        minute=slot_minute % 60,
        second=0,
        microsecond=0,
    )
    start_utc = local_start.astimezone(timezone.utc)
    return BucketIdentity(
        trading_date=local.date().isoformat(),
        session_phase=phase,
        slot_start_local=local_start.strftime("%H:%M"),
        bucket_start_utc=start_utc,
        bucket_end_utc=start_utc + timedelta(seconds=BUCKET_SECONDS),
    )


def trading_bucket_starts(trading_date: date) -> tuple[datetime, ...]:
    """Return all 15-minute starts in the configured three market sessions."""
    if not isinstance(trading_date, date) or isinstance(trading_date, datetime):
        raise TypeError("trading_date must be a date.")
    if trading_date.weekday() >= 5:
        return ()
    starts: list[datetime] = []
    for session_start, session_end in (
        (time(9, 15), time(10, 0)),
        (time(10, 0), time(14, 30)),
        (time(14, 30), time(15, 30)),
    ):
        local_start = datetime.combine(
            trading_date, session_start, tzinfo=INDIA_TIMEZONE
        )
        local_end = datetime.combine(
            trading_date, session_end, tzinfo=INDIA_TIMEZONE
        )
        while local_start < local_end:
            starts.append(local_start.astimezone(timezone.utc))
            local_start += timedelta(seconds=BUCKET_SECONDS)
    return tuple(starts)


def _identity_for_bucket_start(bucket_start: datetime) -> BucketIdentity:
    start = _as_utc(bucket_start, "bucket_start")
    if start.microsecond or int(start.timestamp()) % BUCKET_SECONDS:
        raise ValueError("bucket_start must be aligned to a 15-minute boundary.")
    identity = classify_session_bucket(start)
    if identity is None or identity.bucket_start_utc != start:
        raise ValueError("bucket_start must be inside an exchange trading session.")
    return identity


def record_market_calendar_day(
    database_path: str | Path,
    trading_date: date | str,
    *,
    is_trading_day: bool,
    source: str,
) -> None:
    """Record an explicitly sourced calendar decision for one local date."""
    day = (
        date.fromisoformat(trading_date)
        if isinstance(trading_date, str)
        else trading_date
    )
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError("trading_date must be a date or ISO-8601 date string.")
    if not isinstance(is_trading_day, bool):
        raise TypeError("is_trading_day must be a boolean.")
    if day in PENDING_SPECIAL_SESSION_DATES and is_trading_day:
        raise ValueError(
            "The 2026-11-08 special session cannot be marked as a regular "
            "trading day until official session timings are configured."
        )
    if day.weekday() >= 5 and is_trading_day:
        raise ValueError("Saturday and Sunday cannot be marked as trading days.")
    if not source.strip():
        raise ValueError("A non-empty market calendar source is required.")
    with closing(sqlite3.connect(database_path, timeout=5)) as connection, connection:
        connection.execute(
            """
            INSERT INTO market_calendar_dates (
                local_date, is_trading_day, calendar_source, updated_at_utc
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT(local_date) DO UPDATE SET
                is_trading_day = excluded.is_trading_day,
                calendar_source = excluded.calendar_source,
                updated_at_utc = excluded.updated_at_utc
            """,
            (
                day.isoformat(),
                int(is_trading_day),
                source.strip(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )


def load_market_calendar_csv(
    database_path: str | Path, calendar_path: str | Path
) -> int:
    """Load explicitly sourced local trading dates from a small CSV file."""
    imported = 0
    with Path(calendar_path).open(encoding="utf-8-sig", newline="") as calendar_file:
        reader = csv.DictReader(calendar_file)
        required_columns = {"local_date", "is_trading_day", "calendar_source"}
        if reader.fieldnames is None or not required_columns.issubset(
            set(reader.fieldnames)
        ):
            raise ValueError(
                "Market calendar CSV must contain local_date, "
                "is_trading_day, and calendar_source columns."
            )
        for line_number, row in enumerate(reader, start=2):
            value = (row["is_trading_day"] or "").strip().lower()
            if value in ("1", "true", "yes"):
                is_trading_day = True
            elif value in ("0", "false", "no"):
                is_trading_day = False
            else:
                raise ValueError(
                    f"Invalid is_trading_day value on calendar line {line_number}."
                )
            try:
                record_market_calendar_day(
                    database_path,
                    row["local_date"] or "",
                    is_trading_day=is_trading_day,
                    source=row["calendar_source"] or "",
                )
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"Invalid market calendar entry on line {line_number}: {error}"
                ) from error
            imported += 1
    return imported


def _database_origin(connection: sqlite3.Connection) -> DataOrigin:
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    is_historical = "historical_dataset_metadata" in tables
    is_simulation = "simulation_mode_metadata" in tables
    if is_historical and is_simulation:
        raise ValueError("Database contains conflicting telemetry origin markers.")
    if is_historical:
        return "historical_synthetic"
    if is_simulation:
        return "accelerated_simulation"
    return "live"


def _calendar_is_trading_day(
    connection: sqlite3.Connection, local_date: str
) -> bool:
    day = date.fromisoformat(local_date)
    if day.weekday() >= 5 or day in PENDING_SPECIAL_SESSION_DATES:
        return False
    row = connection.execute(
        "SELECT is_trading_day FROM market_calendar_dates WHERE local_date = ?",
        (local_date,),
    ).fetchone()
    return row is not None and row[0] == 1


def _phase_from_context(context: object) -> SessionPhase | None:
    if not isinstance(context, dict):
        return None
    value = context.get("session_phase")
    if value == "opening":
        return "opening"
    if value in ("midday", "active_trading"):
        return "active_trading"
    if value == "closing":
        return "closing"
    return None


def _sample_origin(context: object, database_origin: DataOrigin) -> DataOrigin | None:
    if not isinstance(context, dict):
        return None
    origin = context.get("data_origin")
    if origin is not None:
        return origin if origin in _ORIGINS else None
    if context.get("simulation_speed", 1) != 1:
        return "accelerated_simulation"
    return database_origin


def _summary(values: list[float]) -> tuple[float | None, float | None, float | None, float | None]:
    if not values:
        return None, None, None, None
    center = statistics.median(values)
    return (
        statistics.fmean(values),
        center,
        max(values),
        statistics.median(abs(value - center) for value in values),
    )


def aggregate_15m_bucket(
    database_path: str | Path,
    bucket_start: datetime,
    *,
    minimum_coverage: float = DEFAULT_MINIMUM_COVERAGE,
    data_origin: DataOrigin | None = None,
    as_of_utc: datetime | None = None,
) -> BucketSummary:
    """Aggregate one completed session bucket without consulting detector flags."""
    if not 0 < minimum_coverage <= 1:
        raise ValueError("minimum_coverage must be greater than 0 and at most 1.")
    identity = _identity_for_bucket_start(bucket_start)
    completed_at = _as_utc(
        as_of_utc or datetime.now(timezone.utc), "as_of_utc"
    )
    if identity.bucket_end_utc > completed_at:
        raise ValueError("Only completed 15-minute buckets can be aggregated.")

    start_bound = identity.bucket_start_utc.strftime("%Y-%m-%dT%H:%M:%S")
    end_bound = identity.bucket_end_utc.strftime("%Y-%m-%dT%H:%M:%S")
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        database_origin = _database_origin(connection)
        resolved_origin = data_origin or database_origin
        if resolved_origin not in _ORIGINS:
            raise ValueError("Unsupported telemetry data origin.")
        is_trading_day = _calendar_is_trading_day(
            connection, identity.trading_date
        )
        rows = connection.execute(
            """
            SELECT timestamp_utc, cpu_utilization_pct, ram_utilization_pct,
                   transaction_throughput_tps, workload_context_json
            FROM telemetry_samples
            WHERE timestamp_utc >= ? AND timestamp_utc < ?
            ORDER BY timestamp_utc
            """,
            (start_bound, end_bound),
        ).fetchall()

    metric_values: dict[MetricName, list[float]] = {
        "cpu": [],
        "ram": [],
        "tps": [],
    }
    seen_seconds: set[int] = set()
    sample_count = len(rows)
    invalid_count = 0
    structural_invalid_count = 0
    structurally_valid_sample_count = 0
    injected_sample_count = 0
    for row in rows:
        try:
            timestamp = datetime.fromisoformat(row[0])
            if timestamp.tzinfo is None or timestamp.utcoffset() != timedelta(0):
                raise ValueError("timestamp_utc must be UTC-aware.")
            timestamp = timestamp.astimezone(timezone.utc)
            if not identity.bucket_start_utc <= timestamp < identity.bucket_end_utc:
                raise ValueError("timestamp is outside the bucket.")
            if timestamp.microsecond:
                raise ValueError("1 Hz bucket timestamps must be whole seconds.")
            context = json.loads(row[4])
            if not isinstance(context, dict):
                raise ValueError("workload context must be a JSON object.")
            observed_phase = _phase_from_context(context)
            if observed_phase != identity.session_phase:
                raise ValueError("workload context does not match the session.")
            if _sample_origin(context, database_origin) != resolved_origin:
                raise ValueError("sample origin does not match the selected source.")
            if context.get("anomaly_injected") is True:
                injected_sample_count += 1
        except (OverflowError, TypeError, ValueError, json.JSONDecodeError):
            invalid_count += 1
            structural_invalid_count += 1
            continue
        seen_seconds.add(math.floor(timestamp.timestamp()))
        structurally_valid_sample_count += 1
        invalid_metric = False
        for metric, raw_value, upper_bound in (
            ("cpu", row[1], 100.0),
            ("ram", row[2], 100.0),
            ("tps", row[3], None),
        ):
            try:
                value = float(raw_value)
                if (
                    not math.isfinite(value)
                    or value < 0
                    or (upper_bound is not None and value > upper_bound)
                    or (metric == "tps" and not value.is_integer())
                ):
                    raise ValueError("metric value is outside its valid range.")
            except (OverflowError, TypeError, ValueError):
                invalid_metric = True
                continue
            metric_values[metric].append(value)
        if invalid_metric:
            invalid_count += 1

    unique_seconds = len(seen_seconds)
    duplicate_second_count = max(
        0, structurally_valid_sample_count - unique_seconds
    )
    coverage_pct = round(
        min(100.0, unique_seconds / EXPECTED_SAMPLES_PER_BUCKET * 100), 3
    )
    cpu_values = metric_values["cpu"]
    ram_values = metric_values["ram"]
    throughput_values = metric_values["tps"]
    cpu_mean, cpu_median, cpu_max, cpu_mad = _summary(cpu_values)
    ram_mean = statistics.fmean(ram_values) if ram_values else None
    ram_median = statistics.median(ram_values) if ram_values else None
    throughput_mean = (
        statistics.fmean(throughput_values) if throughput_values else None
    )
    throughput_median = (
        statistics.median(throughput_values) if throughput_values else None
    )
    is_complete = (
        coverage_pct >= minimum_coverage * 100
        and invalid_count == 0
        and duplicate_second_count == 0
    )
    is_contaminated = (
        injected_sample_count > 0
        or invalid_count > 0
        or duplicate_second_count > 0
    )
    eligible = is_trading_day and is_complete and not is_contaminated
    return BucketSummary(
        data_origin=resolved_origin,
        identity=identity,
        sample_count=sample_count,
        unique_second_count=unique_seconds,
        expected_sample_count=EXPECTED_SAMPLES_PER_BUCKET,
        coverage_pct=coverage_pct,
        invalid_count=invalid_count,
        duplicate_second_count=duplicate_second_count,
        injected_sample_count=injected_sample_count,
        cpu_mean_pct=cpu_mean,
        cpu_median_pct=cpu_median,
        cpu_max_pct=cpu_max,
        cpu_mad_pct=cpu_mad,
        ram_mean_pct=ram_mean,
        throughput_mean_tps=throughput_mean,
        is_complete=is_complete,
        is_contaminated=is_contaminated,
        is_trading_day=is_trading_day,
        eligible_for_baseline=eligible,
        aggregated_at_utc=datetime.now(timezone.utc).isoformat(),
        structural_invalid_count=structural_invalid_count,
        cpu_valid_sample_count=len(cpu_values),
        ram_valid_sample_count=len(ram_values),
        throughput_valid_sample_count=len(throughput_values),
        ram_median_pct=ram_median,
        throughput_median_tps=throughput_median,
    )


def persist_bucket_summary(
    database_path: str | Path, summary: BucketSummary
) -> None:
    """Persist or refresh a deterministic bucket aggregate idempotently."""
    with closing(sqlite3.connect(database_path, timeout=5)) as connection, connection:
        connection.execute(
            """
            INSERT INTO telemetry_buckets_15m (
                data_origin, bucket_start_utc, bucket_end_utc, trading_date,
                session_phase, slot_start_local, sample_count,
                unique_second_count, expected_sample_count, coverage_pct,
                invalid_count, duplicate_second_count, structural_invalid_count,
                injected_sample_count, cpu_valid_sample_count,
                ram_valid_sample_count, throughput_valid_sample_count,
                cpu_mean_pct, cpu_median_pct, cpu_max_pct, cpu_mad_pct,
                ram_mean_pct, ram_median_pct, throughput_mean_tps,
                throughput_median_tps, is_complete, is_contaminated,
                is_trading_day, confirmed_anomalous, aggregated_at_utc
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, 0, ?
            )
            ON CONFLICT(data_origin, bucket_start_utc) DO UPDATE SET
                bucket_end_utc = excluded.bucket_end_utc,
                trading_date = excluded.trading_date,
                session_phase = excluded.session_phase,
                slot_start_local = excluded.slot_start_local,
                sample_count = excluded.sample_count,
                unique_second_count = excluded.unique_second_count,
                expected_sample_count = excluded.expected_sample_count,
                coverage_pct = excluded.coverage_pct,
                invalid_count = excluded.invalid_count,
                duplicate_second_count = excluded.duplicate_second_count,
                structural_invalid_count = excluded.structural_invalid_count,
                injected_sample_count = excluded.injected_sample_count,
                cpu_valid_sample_count = excluded.cpu_valid_sample_count,
                ram_valid_sample_count = excluded.ram_valid_sample_count,
                throughput_valid_sample_count =
                    excluded.throughput_valid_sample_count,
                cpu_mean_pct = excluded.cpu_mean_pct,
                cpu_median_pct = excluded.cpu_median_pct,
                cpu_max_pct = excluded.cpu_max_pct,
                cpu_mad_pct = excluded.cpu_mad_pct,
                ram_mean_pct = excluded.ram_mean_pct,
                ram_median_pct = excluded.ram_median_pct,
                throughput_mean_tps = excluded.throughput_mean_tps,
                throughput_median_tps = excluded.throughput_median_tps,
                is_complete = excluded.is_complete,
                is_contaminated = excluded.is_contaminated,
                is_trading_day = excluded.is_trading_day,
                aggregated_at_utc = excluded.aggregated_at_utc
            """,
            (
                summary.data_origin,
                summary.identity.bucket_start_utc.isoformat(),
                summary.identity.bucket_end_utc.isoformat(),
                summary.identity.trading_date,
                summary.identity.session_phase,
                summary.identity.slot_start_local,
                summary.sample_count,
                summary.unique_second_count,
                summary.expected_sample_count,
                summary.coverage_pct,
                summary.invalid_count,
                summary.duplicate_second_count,
                summary.structural_invalid_count,
                summary.injected_sample_count,
                summary.cpu_valid_sample_count,
                summary.ram_valid_sample_count,
                summary.throughput_valid_sample_count,
                summary.cpu_mean_pct,
                summary.cpu_median_pct,
                summary.cpu_max_pct,
                summary.cpu_mad_pct,
                summary.ram_mean_pct,
                summary.ram_median_pct,
                summary.throughput_mean_tps,
                summary.throughput_median_tps,
                int(summary.is_complete),
                int(summary.is_contaminated),
                int(summary.is_trading_day),
                summary.aggregated_at_utc,
            ),
        )


def build_historical_cpu_baseline(
    database_path: str | Path,
    target: BucketSummary,
    *,
    computed_at_utc: datetime | None = None,
) -> HistoricalBaseline:
    """Select up to seven valid same-slot buckets over a 7/14/28-day search."""
    computed_at = _as_utc(
        computed_at_utc or datetime.now(timezone.utc), "computed_at_utc"
    ).isoformat()
    target_start = target.identity.bucket_start_utc.isoformat()
    selected: list[tuple[str, float]] = []
    searched = 0
    target_is_eligible = False
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        target_is_trading_day = _calendar_is_trading_day(
            connection, target.identity.trading_date
        )
        target_is_eligible = (
            target_is_trading_day
            and target.is_complete
            and target.invalid_count == 0
            and target.duplicate_second_count == 0
        )
        if target_is_eligible:
            candidate_dates = [
                row[0]
                for row in connection.execute(
                    """
                    SELECT local_date FROM market_calendar_dates
                    WHERE is_trading_day = 1 AND local_date < ?
                      AND strftime('%w', local_date) NOT IN ('0', '6')
                      AND local_date NOT IN (
                          '2026-11-08'
                      )
                    ORDER BY local_date DESC LIMIT 28
                    """,
                    (target.identity.trading_date,),
                )
            ]
            for lookback in BASELINE_LOOKBACK_STEPS:
                searched = min(lookback, len(candidate_dates))
                dates = candidate_dates[:lookback]
                if not dates:
                    continue
                placeholders = ",".join("?" for _ in dates)
                rows = connection.execute(
                    f"""
                    SELECT bucket_start_utc, cpu_median_pct
                    FROM telemetry_buckets_15m
                    WHERE data_origin = ?
                      AND session_phase = ?
                      AND slot_start_local = ?
                      AND trading_date IN ({placeholders})
                      AND is_complete = 1
                      AND is_contaminated = 0
                      AND is_trading_day = 1
                      AND confirmed_anomalous = 0
                      AND cpu_median_pct IS NOT NULL
                    ORDER BY trading_date DESC, bucket_start_utc DESC
                    LIMIT 7
                    """,
                    (
                        target.data_origin,
                        target.identity.session_phase,
                        target.identity.slot_start_local,
                        *dates,
                    ),
                ).fetchall()
                selected = [(row[0], float(row[1])) for row in rows]
                if len(selected) >= BASELINE_MINIMUM_BUCKETS:
                    break

    count = len(selected)
    if count <= 2:
        readiness: ReadinessState = "INSUFFICIENT_DATA"
        if not target_is_eligible:
            explanation = (
                "The target is not validated as a complete, uncontaminated "
                "market-calendar trading bucket; no baseline decision is available."
            )
        else:
            explanation = (
                f"Only {count} valid comparable historical bucket(s) were found; "
                "at least 7 are required before an official decision."
            )
    elif count <= 6:
        readiness = "WARMING_UP"
        explanation = (
            f"{count} valid comparable historical buckets were found; "
            "at least 7 are required before an official decision."
        )
    else:
        readiness = "BASELINE_READY"
        explanation = (
            "Seven valid comparable historical buckets are available. "
            "This phase reports baseline readiness only; no anomaly threshold "
            "or official anomaly decision is applied."
        )
    values = [value for _, value in selected]
    median = statistics.median(values) if values else None
    mad = (
        statistics.median(abs(value - median) for value in values)
        if median is not None
        else None
    )
    return HistoricalBaseline(
        data_origin=target.data_origin,
        target_bucket_start_utc=target_start,
        trading_date=target.identity.trading_date,
        session_phase=target.identity.session_phase,
        slot_start_local=target.identity.slot_start_local,
        readiness_state=readiness,
        selected_bucket_count=count,
        candidate_trading_days_searched=searched,
        cpu_median_pct=median,
        cpu_mad_pct=mad,
        selected_bucket_starts_utc=tuple(start for start, _ in selected),
        explanation=explanation,
        computed_at_utc=computed_at,
    )


def persist_historical_cpu_baseline(
    database_path: str | Path, baseline: HistoricalBaseline
) -> None:
    """Persist a baseline snapshot; repeated processing replaces that snapshot."""
    with closing(sqlite3.connect(database_path, timeout=5)) as connection, connection:
        connection.execute(
            """
            INSERT INTO cpu_bucket_baselines_15m (
                data_origin, target_bucket_start_utc, trading_date,
                session_phase, slot_start_local, readiness_state,
                selected_bucket_count, candidate_trading_days_searched,
                cpu_median_pct, cpu_mad_pct, selected_bucket_starts_json,
                explanation, computed_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(data_origin, target_bucket_start_utc) DO UPDATE SET
                trading_date = excluded.trading_date,
                session_phase = excluded.session_phase,
                slot_start_local = excluded.slot_start_local,
                readiness_state = excluded.readiness_state,
                selected_bucket_count = excluded.selected_bucket_count,
                candidate_trading_days_searched =
                    excluded.candidate_trading_days_searched,
                cpu_median_pct = excluded.cpu_median_pct,
                cpu_mad_pct = excluded.cpu_mad_pct,
                selected_bucket_starts_json =
                    excluded.selected_bucket_starts_json,
                explanation = excluded.explanation,
                computed_at_utc = excluded.computed_at_utc
            """,
            (
                baseline.data_origin,
                baseline.target_bucket_start_utc,
                baseline.trading_date,
                baseline.session_phase,
                baseline.slot_start_local,
                baseline.readiness_state,
                baseline.selected_bucket_count,
                baseline.candidate_trading_days_searched,
                baseline.cpu_median_pct,
                baseline.cpu_mad_pct,
                json.dumps(baseline.selected_bucket_starts_utc),
                baseline.explanation,
                baseline.computed_at_utc,
            ),
        )


_METRIC_BUCKET_COLUMNS: dict[MetricName, tuple[str, str]] = {
    "cpu": ("cpu_median_pct", "cpu_valid_sample_count"),
    "ram": ("ram_median_pct", "ram_valid_sample_count"),
    "tps": ("throughput_median_tps", "throughput_valid_sample_count"),
}
_MINIMUM_VALID_METRIC_SAMPLES = math.ceil(
    EXPECTED_SAMPLES_PER_BUCKET * DEFAULT_MINIMUM_COVERAGE
)


def build_historical_metric_baseline(
    database_path: str | Path,
    target: BucketSummary,
    metric: MetricName,
) -> MetricHistoricalBaseline:
    """Build an independent same-session/slot baseline for one telemetry metric."""
    median_column, valid_count_column = _METRIC_BUCKET_COLUMNS[metric]
    target_start = target.identity.bucket_start_utc.isoformat()
    selected: list[tuple[str, float]] = []
    searched = 0
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        target_is_eligible = (
            _calendar_is_trading_day(connection, target.identity.trading_date)
            and target.coverage_pct >= DEFAULT_MINIMUM_COVERAGE * 100
            and target.structural_invalid_count == 0
            and target.duplicate_second_count == 0
            and getattr(target, valid_count_column)
            >= _MINIMUM_VALID_METRIC_SAMPLES
            and getattr(
                target,
                {
                    "cpu": "cpu_median_pct",
                    "ram": "ram_median_pct",
                    "tps": "throughput_median_tps",
                }[metric],
            )
            is not None
        )
        if target_is_eligible:
            candidate_dates = [
                row[0]
                for row in connection.execute(
                    """
                    SELECT local_date FROM market_calendar_dates
                    WHERE is_trading_day = 1 AND local_date < ?
                      AND strftime('%w', local_date) NOT IN ('0', '6')
                      AND local_date NOT IN ('2026-11-08')
                    ORDER BY local_date DESC LIMIT 28
                    """,
                    (target.identity.trading_date,),
                )
            ]
            for lookback in BASELINE_LOOKBACK_STEPS:
                searched = min(lookback, len(candidate_dates))
                dates = candidate_dates[:lookback]
                if not dates:
                    continue
                placeholders = ",".join("?" for _ in dates)
                rows = connection.execute(
                    f"""
                    SELECT bucket.bucket_start_utc, bucket.{median_column}
                    FROM telemetry_buckets_15m AS bucket
                    WHERE bucket.data_origin = ?
                      AND bucket.session_phase = ?
                      AND bucket.slot_start_local = ?
                      AND bucket.trading_date IN ({placeholders})
                      AND bucket.is_trading_day = 1
                      AND bucket.confirmed_anomalous = 0
                      AND bucket.structural_invalid_count = 0
                      AND bucket.duplicate_second_count = 0
                      AND bucket.injected_sample_count = 0
                      AND bucket.coverage_pct >= ?
                      AND bucket.{valid_count_column} >= ?
                      AND bucket.{median_column} IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM metric_bucket_decisions_15m AS prior
                          WHERE prior.data_origin = bucket.data_origin
                            AND prior.bucket_start_utc = bucket.bucket_start_utc
                            AND prior.metric = ?
                            AND prior.status IN ('HIGH_ANOMALY', 'LOW_ANOMALY')
                      )
                    ORDER BY bucket.trading_date DESC,
                             bucket.bucket_start_utc DESC
                    LIMIT 7
                    """,
                    (
                        target.data_origin,
                        target.identity.session_phase,
                        target.identity.slot_start_local,
                        *dates,
                        DEFAULT_MINIMUM_COVERAGE * 100,
                        _MINIMUM_VALID_METRIC_SAMPLES,
                        metric,
                    ),
                ).fetchall()
                selected = [(row[0], float(row[1])) for row in rows]
                if len(selected) >= BASELINE_MINIMUM_BUCKETS:
                    break

    count = len(selected)
    if count <= 2:
        readiness: ReadinessState = "INSUFFICIENT_DATA"
        detail = f"Only {count} valid comparable historical {metric.upper()} bucket(s) were found."
    elif count <= 6:
        readiness = "WARMING_UP"
        detail = f"{count} valid comparable historical {metric.upper()} buckets were found."
    else:
        readiness = "BASELINE_READY"
        detail = f"Seven valid comparable historical {metric.upper()} buckets are available."
    if not target_is_eligible:
        readiness = "INSUFFICIENT_DATA"
        detail = (
            f"The target {metric.upper()} bucket does not meet its independent "
            "sample-quality requirements."
        )
    values = [value for _, value in selected]
    median = statistics.median(values) if values else None
    mad = (
        statistics.median(abs(value - median) for value in values)
        if median is not None
        else None
    )
    return MetricHistoricalBaseline(
        metric=metric,
        data_origin=target.data_origin,
        target_bucket_start_utc=target_start,
        readiness_state=readiness,
        selected_bucket_count=count,
        candidate_trading_days_searched=searched,
        median=median,
        mad=mad,
        selected_bucket_starts_utc=tuple(start for start, _ in selected),
        explanation=detail,
    )


def _metric_target_value(target: BucketSummary, metric: MetricName) -> float | None:
    return getattr(
        target,
        {
            "cpu": "cpu_median_pct",
            "ram": "ram_median_pct",
            "tps": "throughput_median_tps",
        }[metric],
    )


def _metric_historical_values(
    database_path: str | Path, baseline: MetricHistoricalBaseline
) -> list[float]:
    if not baseline.selected_bucket_starts_utc:
        return []
    median_column, valid_count_column = _METRIC_BUCKET_COLUMNS[baseline.metric]
    placeholders = ",".join("?" for _ in baseline.selected_bucket_starts_utc)
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        rows = connection.execute(
            f"""
            SELECT bucket.{median_column}
            FROM telemetry_buckets_15m AS bucket
            WHERE bucket.data_origin = ?
              AND bucket.bucket_start_utc IN ({placeholders})
              AND bucket.structural_invalid_count = 0
              AND bucket.duplicate_second_count = 0
              AND bucket.injected_sample_count = 0
              AND bucket.{valid_count_column} >= ?
              AND bucket.{median_column} IS NOT NULL
            """,
            (
                baseline.data_origin,
                *baseline.selected_bucket_starts_utc,
                _MINIMUM_VALID_METRIC_SAMPLES,
            ),
        ).fetchall()
    return [float(row[0]) for row in rows]


def persist_metric_official_decision(
    database_path: str | Path,
    target: BucketSummary,
    baseline: MetricHistoricalBaseline,
    score: MetricBucketScore,
) -> MetricOfficialDecision:
    """Persist an official independent metric decision and contiguous anomaly duration."""
    anomalous = score.status in ("HIGH_ANOMALY", "LOW_ANOMALY")
    consecutive_count = 0
    if anomalous:
        previous_start = (
            target.identity.bucket_start_utc - timedelta(seconds=BUCKET_SECONDS)
        ).isoformat()
        with closing(sqlite3.connect(database_path, timeout=5)) as connection:
            previous = connection.execute(
                """
                SELECT consecutive_anomaly_count
                FROM metric_bucket_decisions_15m
                WHERE data_origin = ? AND metric = ? AND bucket_start_utc = ?
                  AND trading_date = ? AND session_phase = ?
                  AND status IN ('HIGH_ANOMALY', 'LOW_ANOMALY')
                ORDER BY decided_at_utc DESC
                LIMIT 1
                """,
                (
                    target.data_origin,
                    score.metric,
                    previous_start,
                    target.identity.trading_date,
                    target.identity.session_phase,
                ),
            ).fetchone()
        consecutive_count = int(previous[0]) + 1 if previous is not None else 1
    duration = consecutive_count * BUCKET_SECONDS
    with closing(sqlite3.connect(database_path, timeout=5)) as connection, connection:
        connection.execute(
            """
            INSERT INTO metric_bucket_decisions_15m (
                data_origin, bucket_start_utc, bucket_end_utc, trading_date,
                session_phase, slot_start_local, metric, readiness_state,
                status, scoring_version, score, high_score, low_score,
                score_threshold, baseline_median, baseline_mad, robust_scale,
                target_median, expected_lower, expected_upper,
                selected_bucket_count, candidate_trading_days_searched,
                selected_bucket_starts_json, consecutive_anomaly_count,
                consecutive_anomaly_duration_seconds, decision_reason,
                decided_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(data_origin, bucket_start_utc, metric, scoring_version)
            DO UPDATE SET
                bucket_end_utc = excluded.bucket_end_utc,
                trading_date = excluded.trading_date,
                session_phase = excluded.session_phase,
                slot_start_local = excluded.slot_start_local,
                readiness_state = excluded.readiness_state,
                status = excluded.status,
                score = excluded.score,
                high_score = excluded.high_score,
                low_score = excluded.low_score,
                score_threshold = excluded.score_threshold,
                baseline_median = excluded.baseline_median,
                baseline_mad = excluded.baseline_mad,
                robust_scale = excluded.robust_scale,
                target_median = excluded.target_median,
                expected_lower = excluded.expected_lower,
                expected_upper = excluded.expected_upper,
                selected_bucket_count = excluded.selected_bucket_count,
                candidate_trading_days_searched =
                    excluded.candidate_trading_days_searched,
                selected_bucket_starts_json =
                    excluded.selected_bucket_starts_json,
                consecutive_anomaly_count = excluded.consecutive_anomaly_count,
                consecutive_anomaly_duration_seconds =
                    excluded.consecutive_anomaly_duration_seconds,
                decision_reason = excluded.decision_reason,
                decided_at_utc = excluded.decided_at_utc
            """,
            (
                target.data_origin,
                target.identity.bucket_start_utc.isoformat(),
                target.identity.bucket_end_utc.isoformat(),
                target.identity.trading_date,
                target.identity.session_phase,
                target.identity.slot_start_local,
                score.metric,
                baseline.readiness_state,
                score.status,
                score.scoring_version,
                score.score,
                score.high_score,
                score.low_score,
                score.threshold,
                score.baseline_median,
                score.baseline_mad,
                score.robust_scale,
                score.target_median,
                score.expected_lower,
                score.expected_upper,
                baseline.selected_bucket_count,
                baseline.candidate_trading_days_searched,
                json.dumps(baseline.selected_bucket_starts_utc),
                consecutive_count,
                duration,
                score.reason,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
    return MetricOfficialDecision(
        metric=score.metric,
        score=score,
        baseline=baseline,
        consecutive_anomaly_count=consecutive_count,
        consecutive_anomaly_duration_seconds=duration,
    )


def _target_cpu_samples(
    database_path: str | Path, target: BucketSummary
) -> list[float]:
    if not target.is_complete or not target.is_trading_day:
        return []
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        rows = connection.execute(
            """
            SELECT cpu_utilization_pct FROM telemetry_samples
            WHERE timestamp_utc >= ? AND timestamp_utc < ?
            ORDER BY timestamp_utc
            """,
            (
                target.identity.bucket_start_utc.strftime("%Y-%m-%dT%H:%M:%S"),
                target.identity.bucket_end_utc.strftime("%Y-%m-%dT%H:%M:%S"),
            ),
        ).fetchall()
    return [float(row[0]) for row in rows]


def _historical_cpu_medians(
    database_path: str | Path, baseline: HistoricalBaseline
) -> list[float]:
    if not baseline.selected_bucket_starts_utc:
        return []
    placeholders = ",".join("?" for _ in baseline.selected_bucket_starts_utc)
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        rows = connection.execute(
            f"""
            SELECT cpu_median_pct FROM telemetry_buckets_15m
            WHERE data_origin = ? AND bucket_start_utc IN ({placeholders})
              AND is_complete = 1 AND is_contaminated = 0
              AND confirmed_anomalous = 0 AND cpu_median_pct IS NOT NULL
            """,
            (
                baseline.data_origin,
                *baseline.selected_bucket_starts_utc,
            ),
        ).fetchall()
    return [float(row[0]) for row in rows]


def persist_official_bucket_decision(
    database_path: str | Path,
    target: BucketSummary,
    baseline: HistoricalBaseline,
    score: BucketScore,
) -> None:
    """Persist one versioned official outcome for the completed target bucket."""
    with closing(sqlite3.connect(database_path, timeout=5)) as connection, connection:
        connection.execute(
            """
            INSERT INTO official_bucket_decisions_15m (
                data_origin, bucket_start_utc, bucket_end_utc, trading_date,
                session_phase, slot_start_local, readiness_state, status,
                scoring_version, score, score_threshold, baseline_median_pct,
                baseline_mad_pct, robust_scale_pct, cpu_deviation_pct,
                expected_lower_pct, expected_upper_pct, target_cpu_mean_pct,
                target_cpu_median_pct, target_cpu_max_pct,
                high_utilization_pct, decision_reason, decided_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      ?, ?, ?, ?)
            ON CONFLICT(data_origin, bucket_start_utc, scoring_version)
            DO UPDATE SET
                bucket_end_utc = excluded.bucket_end_utc,
                trading_date = excluded.trading_date,
                session_phase = excluded.session_phase,
                slot_start_local = excluded.slot_start_local,
                readiness_state = excluded.readiness_state,
                status = excluded.status,
                score = excluded.score,
                score_threshold = excluded.score_threshold,
                baseline_median_pct = excluded.baseline_median_pct,
                baseline_mad_pct = excluded.baseline_mad_pct,
                robust_scale_pct = excluded.robust_scale_pct,
                cpu_deviation_pct = excluded.cpu_deviation_pct,
                expected_lower_pct = excluded.expected_lower_pct,
                expected_upper_pct = excluded.expected_upper_pct,
                target_cpu_mean_pct = excluded.target_cpu_mean_pct,
                target_cpu_median_pct = excluded.target_cpu_median_pct,
                target_cpu_max_pct = excluded.target_cpu_max_pct,
                high_utilization_pct = excluded.high_utilization_pct,
                decision_reason = excluded.decision_reason,
                decided_at_utc = excluded.decided_at_utc
            """,
            (
                target.data_origin,
                target.identity.bucket_start_utc.isoformat(),
                target.identity.bucket_end_utc.isoformat(),
                target.identity.trading_date,
                target.identity.session_phase,
                target.identity.slot_start_local,
                baseline.readiness_state,
                score.status,
                score.scoring_version,
                score.score,
                score.threshold,
                score.baseline_median_pct,
                score.baseline_mad_pct,
                score.robust_scale_pct,
                score.cpu_deviation_pct,
                score.expected_lower_pct,
                score.expected_upper_pct,
                score.target_mean_pct,
                score.target_median_pct,
                score.target_max_pct,
                score.high_utilization_pct,
                score.reason,
                datetime.now(timezone.utc).isoformat(),
            ),
        )


def process_completed_bucket_windows(
    database_path: str | Path,
    *,
    now: datetime | None = None,
    minimum_coverage: float = DEFAULT_MINIMUM_COVERAGE,
) -> int:
    """Persist all completed calendar-approved buckets and their baselines."""
    current_time = _as_utc(now or datetime.now(timezone.utc), "now")
    if not 0 < minimum_coverage <= 1:
        raise ValueError("minimum_coverage must be greater than 0 and at most 1.")

    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        required_tables = {
            "telemetry_samples",
            "market_calendar_dates",
            "telemetry_buckets_15m",
            "cpu_bucket_baselines_15m",
            "official_bucket_decisions_15m",
            "metric_bucket_decisions_15m",
        }
        missing_tables = required_tables - tables
        if missing_tables:
            raise sqlite3.OperationalError(
                "Bucket analysis schema is missing: "
                + ", ".join(sorted(missing_tables))
            )
        sample_range = connection.execute(
            "SELECT MIN(timestamp_utc), MAX(timestamp_utc) FROM telemetry_samples"
        ).fetchone()
        if sample_range is None or sample_range[0] is None:
            return 0
        first_sample = datetime.fromisoformat(sample_range[0])
        latest_sample = datetime.fromisoformat(sample_range[1])
        if (
            first_sample.tzinfo is None
            or first_sample.utcoffset() is None
            or latest_sample.tzinfo is None
            or latest_sample.utcoffset() is None
        ):
            raise ValueError("Telemetry timestamps must be timezone-aware.")
        first_local_date = first_sample.astimezone(INDIA_TIMEZONE).date().isoformat()
        last_local_date = min(
            latest_sample.astimezone(INDIA_TIMEZONE).date(),
            current_time.astimezone(INDIA_TIMEZONE).date(),
        ).isoformat()
        calendar_dates = [
            row[0]
            for row in connection.execute(
                """
                SELECT local_date FROM market_calendar_dates
                WHERE is_trading_day = 1
                  AND local_date >= ? AND local_date <= ?
                  AND strftime('%w', local_date) NOT IN ('0', '6')
                  AND local_date NOT IN (
                      '2026-11-08'
                  )
                ORDER BY local_date
                """,
                (first_local_date, last_local_date),
            )
        ]
        completed_origins = {
            row[0]
            for row in connection.execute(
                """
                SELECT DISTINCT data_origin FROM telemetry_buckets_15m
                """
            )
        }
        database_origin = _database_origin(connection)

    if completed_origins and completed_origins != {database_origin}:
        raise ValueError("Persisted bucket data origin does not match this database.")

    processed = 0
    scoring_config = scoring_config_from_environment()
    metric_configs = metric_scoring_configs_from_environment()
    for local_date in calendar_dates:
        trading_day = date.fromisoformat(local_date)
        for bucket_start in trading_bucket_starts(trading_day):
            bucket_end = bucket_start + timedelta(seconds=BUCKET_SECONDS)
            if bucket_end > current_time:
                continue
            bucket_start_text = bucket_start.isoformat()
            with closing(sqlite3.connect(database_path, timeout=5)) as connection:
                already_processed = connection.execute(
                    """
                    SELECT 1 FROM official_bucket_decisions_15m
                    WHERE data_origin = ? AND bucket_start_utc = ?
                      AND scoring_version = ?
                    """,
                    (
                        database_origin,
                        bucket_start_text,
                        scoring_config.effective_version,
                    ),
                ).fetchone()
                baseline_exists = connection.execute(
                    """
                    SELECT 1 FROM cpu_bucket_baselines_15m
                    WHERE data_origin = ? AND target_bucket_start_utc = ?
                    """,
                    (database_origin, bucket_start_text),
                ).fetchone()
                metric_decisions = {
                    row[0]
                    for row in connection.execute(
                        """
                        SELECT metric FROM metric_bucket_decisions_15m
                        WHERE data_origin = ? AND bucket_start_utc = ?
                          AND scoring_version IN (?, ?, ?)
                        """,
                        (
                            database_origin,
                            bucket_start_text,
                            metric_configs["cpu"].effective_version,
                            metric_configs["ram"].effective_version,
                            metric_configs["tps"].effective_version,
                        ),
                    )
                }
            if (
                already_processed is not None
                and baseline_exists is not None
                and metric_decisions == {"cpu", "ram", "tps"}
            ):
                continue

            summary = aggregate_15m_bucket(
                database_path,
                bucket_start,
                minimum_coverage=minimum_coverage,
                data_origin=database_origin,
                as_of_utc=current_time,
            )
            persist_bucket_summary(database_path, summary)
            baseline = build_historical_cpu_baseline(database_path, summary)
            persist_historical_cpu_baseline(database_path, baseline)
            cpu_samples = _target_cpu_samples(database_path, summary)
            historical_medians = _historical_cpu_medians(database_path, baseline)
            decision = score_cpu_bucket(
                cpu_samples,
                historical_medians,
                readiness_state=baseline.readiness_state,
                config=scoring_config,
            )
            persist_official_bucket_decision(
                database_path, summary, baseline, decision
            )
            for metric, config in metric_configs.items():
                metric_baseline = build_historical_metric_baseline(
                    database_path, summary, metric
                )
                history = _metric_historical_values(
                    database_path, metric_baseline
                )
                target_value = _metric_target_value(summary, metric)
                metric_score = score_metric_bucket(
                    [target_value] if target_value is not None else [],
                    history,
                    readiness_state=metric_baseline.readiness_state,
                    config=config,
                )
                persist_metric_official_decision(
                    database_path,
                    summary,
                    metric_baseline,
                    metric_score,
                )
            processed += 1
    return processed
