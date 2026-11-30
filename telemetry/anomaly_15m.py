"""Session-aware comparison of completed 15-minute telemetry windows."""

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import sqlite3
import statistics
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

WINDOW_SECONDS = 15 * 60
TARGET_EXPECTED_SAMPLES = WINDOW_SECONDS
REFERENCE_EXPECTED_SAMPLES = 2 * WINDOW_SECONDS
DEFAULT_MINIMUM_COVERAGE = 0.90
CPU_SCALE_FLOOR_PCT = 2.0
CPU_LOCATION_SCORE_THRESHOLD = 2.0
CPU_LOCATION_FLOOR_PCT = 8.0
CPU_VARIABILITY_RATIO_THRESHOLD = 2.0
CPU_VARIABILITY_DELTA_FLOOR_PCT = 2.0
CPU_PEAK_DELTA_FLOOR_PCT = 10.0
MINIMUM_FLAGGED_ANOMALY_COUNT = 3
MINIMUM_SUSTAINED_ANOMALY_SECONDS = 3.0
MAX_CONSECUTIVE_ANOMALY_GAP_SECONDS = 1.5
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")

AnalysisStatus = Literal[
    "INSUFFICIENT_DATA",
    "INSUFFICIENT_REFERENCE",
    "SESSION_MIXED",
    "NORMAL",
    "ANOMALOUS",
]


@dataclass(frozen=True)
class Reading:
    timestamp: datetime
    cpu_pct: float
    ram_pct: float
    throughput_tps: int
    session: str
    injected: bool
    flagged: bool


@dataclass(frozen=True)
class WindowData:
    readings: tuple[Reading, ...]
    invalid_count: int
    duplicate_second_count: int
    unique_second_count: int
    flagged_timestamps: tuple[datetime, ...]


@dataclass(frozen=True)
class CpuSummary:
    mean: float | None
    median: float | None
    maximum: float | None
    mad: float | None


@dataclass(frozen=True)
class AnalysisResult:
    target_start_utc: str
    target_end_utc: str
    reference_start_utc: str
    reference_end_utc: str
    session_label: str
    reference_sample_count: int
    reference_usable_sample_count: int
    reference_expected_sample_count: int
    reference_raw_coverage_pct: float
    reference_coverage_pct: float
    target_sample_count: int
    target_expected_sample_count: int
    target_coverage_pct: float
    reference_cpu_mean_pct: float | None
    reference_cpu_median_pct: float | None
    reference_cpu_max_pct: float | None
    reference_cpu_mad_pct: float | None
    target_cpu_mean_pct: float | None
    target_cpu_median_pct: float | None
    target_cpu_max_pct: float | None
    target_cpu_mad_pct: float | None
    cpu_deviation_pct: float | None
    cpu_deviation_score: float | None
    cpu_variability_ratio: float | None
    reference_ram_mean_pct: float | None
    target_ram_mean_pct: float | None
    reference_throughput_mean_tps: float | None
    target_throughput_mean_tps: float | None
    anomaly_count: int
    sustained_anomaly_duration_seconds: float
    reference_excluded_count: int
    reference_contaminated: bool
    target_invalid_count: int
    reference_invalid_count: int
    target_duplicate_second_count: int
    reference_duplicate_second_count: int
    status: AnalysisStatus
    explanation: str
    analysis_timestamp_utc: str


def _as_utc(value: datetime, description: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{description} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _session_for(timestamp: datetime, context: object) -> str:
    local = timestamp.astimezone(INDIA_TIMEZONE)
    if local.weekday() >= 5:
        expected = "weekend"
    else:
        minute_of_day = local.hour * 60 + local.minute
        if 9 * 60 + 15 <= minute_of_day < 10 * 60:
            expected = "opening"
        elif 10 * 60 <= minute_of_day < 14 * 60 + 30:
            expected = "midday"
        elif 14 * 60 + 30 <= minute_of_day < 15 * 60 + 30:
            expected = "closing"
        else:
            expected = "weekday_off_session"

    if isinstance(context, dict):
        phase = context.get("session_phase")
        if phase in ("opening", "midday", "closing", "weekday_off_session", "weekend"):
            return str(phase) if phase == expected else "inconsistent"
        if phase == "weekday_market_session":
            configured_session = context.get("market_session")
            if (
                isinstance(configured_session, str)
                and configured_session
                and configured_session != "09:15-15:30"
            ):
                return f"configured_market:{configured_session}"
            return "inconsistent"
        if phase is not None:
            return "inconsistent"
        profile = context.get("workload_profile")
        if profile == "weekend" and expected != "weekend":
            return "inconsistent"
        if (
            profile == "weekday_off_session"
            and expected != "weekday_off_session"
        ):
            return "inconsistent"

    return expected


def _read_window(
    connection: sqlite3.Connection, start: datetime, end: datetime
) -> WindowData:
    # Prefix bounds include every fractional timestamp in a boundary second;
    # final interval membership is checked after parsing in UTC.
    lower_bound = start.strftime("%Y-%m-%dT%H:%M:%S")
    upper_bound = end.strftime("%Y-%m-%dT%H:%M:%S")
    rows = connection.execute(
        """
        SELECT sample.timestamp_utc, sample.cpu_utilization_pct,
               sample.ram_utilization_pct,
               sample.transaction_throughput_tps,
               sample.workload_context_json,
               CASE WHEN observation.timestamp_utc IS NULL THEN 0 ELSE 1 END
        FROM telemetry_samples AS sample
        LEFT JOIN anomaly_observations AS observation
          ON observation.timestamp_utc = sample.timestamp_utc
        WHERE sample.timestamp_utc >= ? AND sample.timestamp_utc < ?
        ORDER BY sample.timestamp_utc
        """,
        (lower_bound, upper_bound),
    ).fetchall()

    readings: list[Reading] = []
    flagged_timestamps: list[datetime] = []
    invalid_count = 0
    seen_timestamps: set[datetime] = set()
    for row in rows:
        try:
            timestamp = datetime.fromisoformat(row[0])
            if timestamp.tzinfo is None or timestamp.utcoffset() != timedelta(0):
                raise ValueError("timestamp_utc is not UTC-aware")
            timestamp = timestamp.astimezone(timezone.utc)
            if not start <= timestamp < end or timestamp in seen_timestamps:
                invalid_count += 1
                continue
            cpu_pct = float(row[1])
            ram_pct = float(row[2])
            throughput_tps = int(row[3])
            if (
                not math.isfinite(cpu_pct)
                or not math.isfinite(ram_pct)
                or not 0 <= cpu_pct <= 100
                or not 0 <= ram_pct <= 100
                or throughput_tps < 0
            ):
                raise ValueError("telemetry metric is outside its valid range")
            try:
                context = json.loads(row[4])
            except (TypeError, json.JSONDecodeError):
                context = {}
            session = _session_for(timestamp, context)
        except (OverflowError, TypeError, ValueError):
            invalid_count += 1
            continue

        seen_timestamps.add(timestamp)
        flagged = bool(row[5])
        injected = isinstance(context, dict) and context.get("anomaly_injected") is True
        reading = Reading(
            timestamp=timestamp,
            cpu_pct=cpu_pct,
            ram_pct=ram_pct,
            throughput_tps=throughput_tps,
            session=session,
            injected=injected,
            flagged=flagged,
        )
        readings.append(reading)
        if flagged:
            flagged_timestamps.append(timestamp)

    seconds = {math.floor(reading.timestamp.timestamp()) for reading in readings}
    expected_start = math.floor(start.timestamp())
    expected_end = math.floor(end.timestamp())
    unique_seconds = sum(expected_start <= second < expected_end for second in seconds)
    return WindowData(
        readings=tuple(readings),
        invalid_count=invalid_count,
        duplicate_second_count=max(0, len(readings) - unique_seconds),
        unique_second_count=unique_seconds,
        flagged_timestamps=tuple(sorted(set(flagged_timestamps))),
    )


def _cpu_summary(readings: tuple[Reading, ...] | list[Reading]) -> CpuSummary:
    if not readings:
        return CpuSummary(None, None, None, None)
    values = [reading.cpu_pct for reading in readings]
    median = statistics.median(values)
    return CpuSummary(
        mean=statistics.fmean(values),
        median=median,
        maximum=max(values),
        mad=statistics.median(abs(value - median) for value in values),
    )


def _mean(values: list[float] | list[int]) -> float | None:
    return statistics.fmean(values) if values else None


def _coverage(unique_seconds: int, expected_seconds: int) -> float:
    return round(min(100.0, unique_seconds / expected_seconds * 100), 3)


def _sustained_duration(timestamps: tuple[datetime, ...]) -> float:
    if not timestamps:
        return 0.0
    longest = 1.0
    run_start = timestamps[0]
    previous = timestamps[0]
    for timestamp in timestamps[1:]:
        gap = (timestamp - previous).total_seconds()
        if gap <= MAX_CONSECUTIVE_ANOMALY_GAP_SECONDS:
            longest = max(longest, (timestamp - run_start).total_seconds() + 1.0)
        else:
            run_start = timestamp
        previous = timestamp
    return round(min(float(WINDOW_SECONDS), longest), 3)


def analyze_15m_window(
    database_path: str | Path,
    target_end_utc: datetime,
    *,
    minimum_coverage: float = DEFAULT_MINIMUM_COVERAGE,
    analysis_timestamp_utc: datetime | None = None,
) -> AnalysisResult:
    """Analyze the target interval [end-15m, end) against [end-45m, end-15m)."""
    end = _as_utc(target_end_utc, "target_end_utc")
    if end.timestamp() % WINDOW_SECONDS != 0:
        raise ValueError("target_end_utc must be aligned to a 15-minute boundary.")
    if not 0 < minimum_coverage <= 1:
        raise ValueError("minimum_coverage must be greater than 0 and at most 1.")

    target_start = end - timedelta(seconds=WINDOW_SECONDS)
    reference_end = target_start
    reference_start = reference_end - timedelta(seconds=REFERENCE_EXPECTED_SAMPLES)
    analyzed_at = _as_utc(
        analysis_timestamp_utc or datetime.now(timezone.utc),
        "analysis_timestamp_utc",
    )
    with closing(sqlite3.connect(database_path, timeout=5)) as connection, connection:
        reference = _read_window(connection, reference_start, reference_end)
        target = _read_window(connection, target_start, end)

    reference_usable = tuple(
        reading
        for reading in reference.readings
        if not reading.injected and not reading.flagged
    )
    reference_excluded_count = len(reference.readings) - len(reference_usable)
    reference_cpu = _cpu_summary(reference_usable)
    target_cpu = _cpu_summary(target.readings)
    reference_ram_mean = _mean([reading.ram_pct for reading in reference_usable])
    target_ram_mean = _mean([reading.ram_pct for reading in target.readings])
    reference_throughput_mean = _mean(
        [reading.throughput_tps for reading in reference_usable]
    )
    target_throughput_mean = _mean(
        [reading.throughput_tps for reading in target.readings]
    )
    target_coverage = _coverage(target.unique_second_count, TARGET_EXPECTED_SAMPLES)
    reference_raw_coverage = _coverage(
        reference.unique_second_count, REFERENCE_EXPECTED_SAMPLES
    )
    usable_reference_seconds = len(
        {
            math.floor(reading.timestamp.timestamp())
            for reading in reference_usable
        }
    )
    reference_coverage = _coverage(
        usable_reference_seconds, REFERENCE_EXPECTED_SAMPLES
    )
    target_sessions = {reading.session for reading in target.readings}
    reference_sessions = {reading.session for reading in reference.readings}
    session_label = (
        next(iter(target_sessions))
        if len(target_sessions) == 1
        else "mixed"
        if target_sessions
        else "unknown"
    )
    anomaly_count = len(target.flagged_timestamps)
    sustained_duration = _sustained_duration(target.flagged_timestamps)

    deviation = None
    deviation_score = None
    variability_ratio = None
    location_signal = False
    variability_signal = False
    peak_signal = False
    flagged_signal = False
    if (
        reference_cpu.median is not None
        and reference_cpu.mad is not None
        and reference_cpu.maximum is not None
        and target_cpu.median is not None
        and target_cpu.mad is not None
        and target_cpu.maximum is not None
    ):
        deviation = target_cpu.median - reference_cpu.median
        robust_scale = max(1.4826 * reference_cpu.mad, CPU_SCALE_FLOOR_PCT)
        deviation_score = deviation / robust_scale
        variability_ratio = target_cpu.mad / max(reference_cpu.mad, 1.0)
        location_signal = (
            deviation >= CPU_LOCATION_FLOOR_PCT
            and deviation_score >= CPU_LOCATION_SCORE_THRESHOLD
        )
        variability_signal = (
            variability_ratio >= CPU_VARIABILITY_RATIO_THRESHOLD
            and target_cpu.mad - reference_cpu.mad
            >= CPU_VARIABILITY_DELTA_FLOOR_PCT
        )
        peak_signal = (
            target_cpu.maximum - reference_cpu.maximum
            >= max(CPU_PEAK_DELTA_FLOOR_PCT, 2 * robust_scale)
        )
        flagged_signal = anomaly_count > 0 and (
            peak_signal
            or target_cpu.maximum
            >= reference_cpu.median + max(12.0, 1.5 * robust_scale)
        )

    eligible_reference_coverage = minimum_coverage * 100
    sessions_mixed = (
        len(target_sessions) != 1
        or len(reference_sessions) > 1
        or bool(reference_sessions and target_sessions != reference_sessions)
        or "inconsistent" in target_sessions
        or "inconsistent" in reference_sessions
    )
    target_insufficient = (
        target_coverage < eligible_reference_coverage
        or target.invalid_count > 0
    )
    reference_insufficient = (
        reference_coverage < eligible_reference_coverage
        or reference.invalid_count > 0
    )
    reasons: list[str] = []
    if target_insufficient:
        status: AnalysisStatus = "INSUFFICIENT_DATA"
        reasons.append(
            f"Target coverage is {target_coverage:.3f}% "
            f"({target.unique_second_count}/{TARGET_EXPECTED_SAMPLES} unique seconds); "
            f"minimum required is {eligible_reference_coverage:.1f}%."
        )
        if target.invalid_count:
            reasons.append(f"{target.invalid_count} target readings had invalid data.")
    elif sessions_mixed:
        status = "SESSION_MIXED"
        reasons.append(
            "Target and reference windows span different market sessions "
            "or contain multiple session labels; no cross-session comparison was made."
        )
    elif reference_insufficient:
        status = "INSUFFICIENT_REFERENCE"
        reasons.append(
            f"Comparable clean reference coverage is {reference_coverage:.3f}% "
            f"({usable_reference_seconds}/{REFERENCE_EXPECTED_SAMPLES} unique seconds); "
            f"minimum required is {eligible_reference_coverage:.1f}%."
        )
        if reference.invalid_count:
            reasons.append(
                f"{reference.invalid_count} reference readings had invalid data."
            )
    else:
        if location_signal:
            reasons.append(
                f"Target median CPU increased by {deviation:.2f} percentage points "
                f"(robust score {deviation_score:.2f})."
            )
        if variability_signal:
            reasons.append(
                f"Target CPU MAD is {variability_ratio:.2f}x the reference MAD."
            )
        if peak_signal:
            reasons.append(
                "Target maximum CPU materially exceeded the clean reference maximum."
            )
        if flagged_signal or anomaly_count >= MINIMUM_FLAGGED_ANOMALY_COUNT:
            reasons.append(
                f"The per-second detector flagged {anomaly_count} target readings "
                f"across a longest sustained run of {sustained_duration:.1f} seconds."
            )
        elif anomaly_count:
            reasons.append(
                f"The per-second detector flagged {anomaly_count} target reading(s); "
                "this was retained as supporting evidence but did not independently "
                "meet the window-level CPU thresholds."
            )
        if reference_excluded_count:
            reasons.append(
                f"Reference data was contaminated: {reference_excluded_count} "
                "injected or per-second-flagged readings were excluded."
            )
        if not reasons:
            reasons.append(
                "Reference and target CPU location and variability stayed within "
                "the configured robust comparison thresholds."
            )
        status = (
            "ANOMALOUS"
            if location_signal
            or variability_signal
            or peak_signal
            or flagged_signal
            or anomaly_count >= MINIMUM_FLAGGED_ANOMALY_COUNT
            or sustained_duration >= MINIMUM_SUSTAINED_ANOMALY_SECONDS
            else "NORMAL"
        )

    if reference_excluded_count and not any(
        "reference data was contaminated" in reason.lower() for reason in reasons
    ):
        reasons.append(
            f"Reference data was contaminated: {reference_excluded_count} "
            "injected or per-second-flagged readings were excluded."
        )

    return AnalysisResult(
        target_start_utc=_timestamp(target_start),
        target_end_utc=_timestamp(end),
        reference_start_utc=_timestamp(reference_start),
        reference_end_utc=_timestamp(reference_end),
        session_label=session_label,
        reference_sample_count=len(reference.readings),
        reference_usable_sample_count=len(reference_usable),
        reference_expected_sample_count=REFERENCE_EXPECTED_SAMPLES,
        reference_raw_coverage_pct=reference_raw_coverage,
        reference_coverage_pct=reference_coverage,
        target_sample_count=len(target.readings),
        target_expected_sample_count=TARGET_EXPECTED_SAMPLES,
        target_coverage_pct=target_coverage,
        reference_cpu_mean_pct=reference_cpu.mean,
        reference_cpu_median_pct=reference_cpu.median,
        reference_cpu_max_pct=reference_cpu.maximum,
        reference_cpu_mad_pct=reference_cpu.mad,
        target_cpu_mean_pct=target_cpu.mean,
        target_cpu_median_pct=target_cpu.median,
        target_cpu_max_pct=target_cpu.maximum,
        target_cpu_mad_pct=target_cpu.mad,
        cpu_deviation_pct=deviation,
        cpu_deviation_score=deviation_score,
        cpu_variability_ratio=variability_ratio,
        reference_ram_mean_pct=reference_ram_mean,
        target_ram_mean_pct=target_ram_mean,
        reference_throughput_mean_tps=reference_throughput_mean,
        target_throughput_mean_tps=target_throughput_mean,
        anomaly_count=anomaly_count,
        sustained_anomaly_duration_seconds=sustained_duration,
        reference_excluded_count=reference_excluded_count,
        reference_contaminated=reference_excluded_count > 0,
        target_invalid_count=target.invalid_count,
        reference_invalid_count=reference.invalid_count,
        target_duplicate_second_count=target.duplicate_second_count,
        reference_duplicate_second_count=reference.duplicate_second_count,
        status=status,
        explanation=" ".join(reasons),
        analysis_timestamp_utc=_timestamp(analyzed_at),
    )


def _window_end_timestamp(first_sample: datetime) -> int:
    return math.floor(first_sample.timestamp() / WINDOW_SECONDS + 1) * WINDOW_SECONDS


def process_completed_windows(
    database_path: str | Path,
    *,
    now: datetime | None = None,
    minimum_coverage: float = DEFAULT_MINIMUM_COVERAGE,
) -> int:
    """Persist all completed, unprocessed windows, including after restarts."""
    if not 0 < minimum_coverage <= 1:
        raise ValueError("minimum_coverage must be greater than 0 and at most 1.")
    current_time = _as_utc(now or datetime.now(timezone.utc), "now")
    latest_end = math.floor(current_time.timestamp() / WINDOW_SECONDS) * WINDOW_SECONDS
    with closing(sqlite3.connect(database_path, timeout=5)) as connection, connection:
        first_row = connection.execute(
            "SELECT timestamp_utc FROM telemetry_samples ORDER BY timestamp_utc LIMIT 1"
        ).fetchone()
        existing_ends = {
            row[0]
            for row in connection.execute(
                "SELECT target_end_utc FROM anomaly_analysis_15m"
            )
        }
    if first_row is None:
        return 0

    try:
        first_sample = datetime.fromisoformat(first_row[0])
    except (TypeError, ValueError) as error:
        raise ValueError("The earliest telemetry timestamp is invalid.") from error
    first_sample = _as_utc(first_sample, "earliest telemetry timestamp")
    first_end = _window_end_timestamp(first_sample)
    inserted = 0
    for end_epoch in range(first_end, latest_end + 1, WINDOW_SECONDS):
        end = datetime.fromtimestamp(end_epoch, timezone.utc)
        end_text = _timestamp(end)
        if end_text in existing_ends:
            continue
        result = analyze_15m_window(
            database_path,
            end,
            minimum_coverage=minimum_coverage,
            analysis_timestamp_utc=current_time,
        )
        with closing(sqlite3.connect(database_path, timeout=5)) as connection, connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO anomaly_analysis_15m (
                    target_start_utc, target_end_utc, reference_start_utc,
                    reference_end_utc, session_label, reference_sample_count,
                    reference_usable_sample_count,
                    reference_expected_sample_count, reference_raw_coverage_pct,
                    reference_coverage_pct, target_sample_count,
                    target_expected_sample_count, target_coverage_pct,
                    reference_cpu_mean_pct, reference_cpu_median_pct,
                    reference_cpu_max_pct, reference_cpu_mad_pct,
                    target_cpu_mean_pct, target_cpu_median_pct,
                    target_cpu_max_pct, target_cpu_mad_pct, cpu_deviation_pct,
                    cpu_deviation_score, cpu_variability_ratio,
                    reference_ram_mean_pct, target_ram_mean_pct,
                    reference_throughput_mean_tps, target_throughput_mean_tps,
                    anomaly_count, sustained_anomaly_duration_seconds,
                    reference_excluded_count, reference_contaminated,
                    target_invalid_count, reference_invalid_count,
                    target_duplicate_second_count,
                    reference_duplicate_second_count, status, explanation,
                    analysis_timestamp_utc
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    result.target_start_utc,
                    result.target_end_utc,
                    result.reference_start_utc,
                    result.reference_end_utc,
                    result.session_label,
                    result.reference_sample_count,
                    result.reference_usable_sample_count,
                    result.reference_expected_sample_count,
                    result.reference_raw_coverage_pct,
                    result.reference_coverage_pct,
                    result.target_sample_count,
                    result.target_expected_sample_count,
                    result.target_coverage_pct,
                    result.reference_cpu_mean_pct,
                    result.reference_cpu_median_pct,
                    result.reference_cpu_max_pct,
                    result.reference_cpu_mad_pct,
                    result.target_cpu_mean_pct,
                    result.target_cpu_median_pct,
                    result.target_cpu_max_pct,
                    result.target_cpu_mad_pct,
                    result.cpu_deviation_pct,
                    result.cpu_deviation_score,
                    result.cpu_variability_ratio,
                    result.reference_ram_mean_pct,
                    result.target_ram_mean_pct,
                    result.reference_throughput_mean_tps,
                    result.target_throughput_mean_tps,
                    result.anomaly_count,
                    result.sustained_anomaly_duration_seconds,
                    result.reference_excluded_count,
                    int(result.reference_contaminated),
                    result.target_invalid_count,
                    result.reference_invalid_count,
                    result.target_duplicate_second_count,
                    result.reference_duplicate_second_count,
                    result.status,
                    result.explanation,
                    result.analysis_timestamp_utc,
                ),
            )
            if cursor.rowcount == 1:
                inserted += 1
        existing_ends.add(end_text)
    return inserted
