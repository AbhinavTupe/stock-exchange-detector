"""Independent five-minute early-warning detection for completed windows."""

from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
import json
import math
import sqlite3
import statistics
from typing import Literal

from telemetry.bucket_analysis import (
    INDIA_TIMEZONE,
    _database_origin,
    classify_session_bucket,
    trading_bucket_starts,
)
from telemetry.bucket_scoring import (
    MetricName,
    MetricScoringConfig,
    metric_scoring_configs_from_environment,
)
from telemetry.postgres_mirror import sqlite_write_connection

SHORT_WINDOW_SECONDS = 5 * 60
SHORT_MINIMUM_COVERAGE = 0.90
SHORT_BASELINE_BUCKETS = 7
SHORT_LOOKBACK_DAYS = 28
SHORT_PEAK_MINIMUM_SECONDS = 60
SHORT_SCORING_VERSION = "metric-median-mad-short-v1"

EarlyStatus = Literal[
    "NORMAL", "EARLY_WARNING", "INSUFFICIENT_DATA", "WARMING_UP"
]


@dataclass(frozen=True)
class ShortWindowDecision:
    metric: MetricName
    status: EarlyStatus
    readiness_state: Literal["INSUFFICIENT_DATA", "WARMING_UP", "BASELINE_READY"]
    window_start_utc: str
    window_end_utc: str
    trading_date: str
    session_phase: str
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
    threshold: float
    selected_bucket_count: int
    drift_confirmed: bool
    explanation: str

    @property
    def direction(self) -> str | None:
        if self.status != "EARLY_WARNING":
            return None
        return "HIGH" if (self.high_score or 0) >= self.threshold else "LOW"


def _window_identity(window_end: datetime) -> tuple[datetime, str, str, str]:
    end = window_end.astimezone(timezone.utc)
    if end.tzinfo is None or end.utcoffset() is None:
        raise ValueError("window_end must be timezone-aware.")
    if int(end.timestamp()) % SHORT_WINDOW_SECONDS:
        raise ValueError("window_end must align to a five-minute boundary.")
    start = end - timedelta(seconds=SHORT_WINDOW_SECONDS)
    identity = classify_session_bucket(end - timedelta(microseconds=1))
    if identity is None:
        raise ValueError("window must be inside a configured trading session.")
    local_start = start.astimezone(INDIA_TIMEZONE)
    return start, local_start.date().isoformat(), identity.session_phase, local_start.strftime("%H:%M")


def _origin_for_context(context: object, database_origin: str) -> str:
    if isinstance(context, dict) and context.get("data_origin") in {
        "live", "historical_synthetic", "accelerated_simulation"
    }:
        return str(context["data_origin"])
    return database_origin


def _metric_value(row: sqlite3.Row, metric: MetricName) -> float | None:
    column = {
        "cpu": "cpu_utilization_pct",
        "ram": "ram_utilization_pct",
        "tps": "transaction_throughput_tps",
    }[metric]
    value = row[column]
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0 or (metric in ("cpu", "ram") and value > 100):
        return None
    if metric == "tps" and not value.is_integer():
        return None
    return value


def _read_values(
    connection: sqlite3.Connection,
    start: datetime,
    end: datetime,
    metric: MetricName,
    database_origin: str,
    *,
    exclude_injected: bool,
) -> tuple[list[tuple[int, float]], int, int]:
    rows = connection.execute(
        """
        SELECT timestamp_utc, cpu_utilization_pct, ram_utilization_pct,
               transaction_throughput_tps, workload_context_json
        FROM telemetry_samples
        WHERE timestamp_utc >= ? AND timestamp_utc < ?
        ORDER BY timestamp_utc
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    values: list[tuple[int, float]] = []
    seconds: set[int] = set()
    injected = 0
    for row in rows:
        try:
            context = json.loads(row["workload_context_json"])
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if _origin_for_context(context, database_origin) != database_origin:
            continue
        if isinstance(context, dict) and context.get("anomaly_injected") is True:
            injected += 1
            if exclude_injected:
                continue
        value = _metric_value(row, metric)
        if value is not None:
            timestamp = datetime.fromisoformat(
                row["timestamp_utc"]
            ).astimezone(timezone.utc)
            second = math.floor(timestamp.timestamp())
            seconds.add(second)
            values.append((second, value))
    return values, len(seconds), injected


def _trading_dates_before(
    connection: sqlite3.Connection, target_date: str
) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            """
            SELECT local_date FROM market_calendar_dates
            WHERE is_trading_day = 1 AND local_date < ?
            ORDER BY local_date DESC LIMIT ?
            """,
            (target_date, SHORT_LOOKBACK_DAYS),
        )
    ]


def _score(
    target: list[float],
    history: list[float],
    config: MetricScoringConfig,
) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    if not target or not history:
        return None, None, None, None, None
    target_median = statistics.median(target)
    baseline_median = statistics.median(history)
    baseline_mad = statistics.median(abs(value - baseline_median) for value in history)
    scale = max(1.4826 * baseline_mad, config.mad_scale_floor)
    high = (target_median - baseline_median) / scale
    low = (baseline_median - target_median) / scale
    return target_median, baseline_median, baseline_mad, scale, max(high, low)


def _has_sustained_extreme(
    values: list[tuple[int, float]],
    baseline_median: float,
    scale: float,
    threshold: float,
    *,
    high: bool,
) -> bool:
    boundary = baseline_median + threshold * scale if high else baseline_median - threshold * scale
    unique_values: dict[int, float] = {}
    for timestamp, value in values:
        unique_values.setdefault(timestamp, value)
    previous_timestamp: int | None = None
    run = 0
    for timestamp in sorted(unique_values):
        value = unique_values[timestamp]
        if (
            previous_timestamp is None
            or timestamp != previous_timestamp + 1
        ):
            run = 0
        if value >= boundary if high else value <= boundary:
            run += 1
            if run >= SHORT_PEAK_MINIMUM_SECONDS:
                return True
        else:
            run = 0
        previous_timestamp = timestamp
    return False


def evaluate_short_window(
    database_path: str,
    window_end: datetime,
    *,
    minimum_coverage: float = SHORT_MINIMUM_COVERAGE,
    configs: dict[MetricName, MetricScoringConfig] | None = None,
    prior_decisions: dict[MetricName, list[ShortWindowDecision]] | None = None,
) -> dict[MetricName, ShortWindowDecision]:
    """Evaluate one completed five-minute window without changing 15-minute state."""
    if not 0 < minimum_coverage <= 1:
        raise ValueError("minimum_coverage must be greater than 0 and at most 1.")
    start, trading_date, phase, slot = _window_identity(window_end)
    end = start + timedelta(seconds=SHORT_WINDOW_SECONDS)
    configs = configs or metric_scoring_configs_from_environment()
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        database_origin = _database_origin(connection)
        target: dict[MetricName, tuple[list[tuple[int, float]], int, int]] = {
            metric: _read_values(
                connection, start, end, metric, database_origin, exclude_injected=False
            )
            for metric in ("cpu", "ram", "tps")
        }
        dates = _trading_dates_before(connection, trading_date)
        historical: dict[MetricName, list[float]] = {"cpu": [], "ram": [], "tps": []}
        selected_counts = {metric: 0 for metric in historical}
        for historical_date in dates:
            local_start = datetime.fromisoformat(
                f"{historical_date}T{slot}:00+05:30"
            )
            historical_start = local_start.astimezone(timezone.utc)
            historical_end = historical_start + timedelta(seconds=SHORT_WINDOW_SECONDS)
            for metric in historical:
                values, seconds, injected = _read_values(
                    connection,
                    historical_start,
                    historical_end,
                    metric,
                    database_origin,
                    exclude_injected=True,
                )
                if (
                    seconds >= SHORT_WINDOW_SECONDS * minimum_coverage
                    and len(values) >= SHORT_WINDOW_SECONDS * minimum_coverage
                    and injected == 0
                ):
                    historical[metric].append(
                        statistics.median(value for _, value in values)
                    )
                    selected_counts[metric] += 1
            if all(count >= SHORT_BASELINE_BUCKETS for count in selected_counts.values()):
                break

    decisions: dict[MetricName, ShortWindowDecision] = {}
    for metric, config in configs.items():
        values, seconds, injected = target[metric]
        coverage = round(min(100.0, seconds / SHORT_WINDOW_SECONDS * 100), 3)
        count = min(selected_counts[metric], SHORT_BASELINE_BUCKETS)
        history = historical[metric][:SHORT_BASELINE_BUCKETS]
        metric_values = [value for _, value in values]
        target_median, baseline_median, mad, scale, score = _score(
            metric_values, history, config
        )
        readiness: Literal["INSUFFICIENT_DATA", "WARMING_UP", "BASELINE_READY"]
        if (
            coverage < minimum_coverage * 100
            or len({timestamp for timestamp, _ in values})
            < SHORT_WINDOW_SECONDS * minimum_coverage
        ):
            readiness = "INSUFFICIENT_DATA"
        elif count < 3:
            readiness = "INSUFFICIENT_DATA"
        elif count < SHORT_BASELINE_BUCKETS:
            readiness = "WARMING_UP"
        else:
            readiness = "BASELINE_READY"
        high = low = None
        status: EarlyStatus = readiness
        peak_warning = False
        if readiness == "BASELINE_READY" and score is not None:
            high = (target_median - baseline_median) / scale
            low = (baseline_median - target_median) / scale
            status = "EARLY_WARNING" if score >= config.score_threshold else "NORMAL"
            if status == "NORMAL":
                peak_high = (max(metric_values) - baseline_median) / scale
                peak_low = (baseline_median - min(metric_values)) / scale
                high_peak = _has_sustained_extreme(
                    values,
                    baseline_median,
                    scale,
                    config.score_threshold,
                    high=True,
                )
                low_peak = _has_sustained_extreme(
                    values,
                    baseline_median,
                    scale,
                    config.score_threshold,
                    high=False,
                )
                if high_peak or low_peak:
                    high = peak_high
                    low = peak_low
                    score = max(peak_high, peak_low)
                    status = "EARLY_WARNING"
                    peak_warning = True
        drift = status == "EARLY_WARNING" and confirm_gradual_drift(
            [*(prior_decisions or {}).get(metric, []),]
            + [ShortWindowDecision(
                metric=metric, status=status, readiness_state=readiness,
                window_start_utc=start.isoformat(), window_end_utc=end.isoformat(),
                trading_date=trading_date, session_phase=phase, slot_start_local=slot,
                sample_count=len(values), coverage_pct=coverage,
                target_median=target_median, baseline_median=baseline_median,
                baseline_mad=mad, robust_scale=scale, score=score,
                high_score=high, low_score=low, threshold=config.score_threshold,
                selected_bucket_count=count, drift_confirmed=False, explanation="",
            )],
            minimum_consecutive=2,
        )
        explanation = (
            "EARLY_WARNING from a complete five-minute window with a "
            "sustained one-minute extreme."
            if peak_warning
            else "EARLY_WARNING from a complete five-minute window."
            if status == "EARLY_WARNING"
            else "No supported five-minute anomaly."
            if status == "NORMAL"
            else "Five-minute target or historical baseline is insufficient."
        )
        decisions[metric] = ShortWindowDecision(
            metric=metric, status=status, readiness_state=readiness,
            window_start_utc=start.isoformat(), window_end_utc=end.isoformat(),
            trading_date=trading_date, session_phase=phase, slot_start_local=slot,
            sample_count=len(values), coverage_pct=coverage,
            target_median=target_median, baseline_median=baseline_median,
            baseline_mad=mad, robust_scale=scale, score=score,
            high_score=high, low_score=low, threshold=config.score_threshold,
            selected_bucket_count=count, drift_confirmed=drift, explanation=explanation,
        )
    return decisions


def confirm_gradual_drift(
    decisions: list[ShortWindowDecision], *, minimum_consecutive: int = 2
) -> bool:
    """Require consecutive complete warnings in one direction before drift confirmation."""
    if minimum_consecutive < 2:
        raise ValueError("minimum_consecutive must be at least 2.")
    if len(decisions) < minimum_consecutive:
        return False
    recent = decisions[-minimum_consecutive:]
    directions = [decision.direction for decision in recent]
    return (
        all(decision.status == "EARLY_WARNING" for decision in recent)
        and directions[0] is not None
        and len(set(directions)) == 1
    )


def persist_short_window_decisions(
    database_path: str, decisions: dict[MetricName, ShortWindowDecision]
) -> None:
    """Persist one idempotent result per metric and completed window."""
    with sqlite_write_connection(database_path, timeout=5) as connection:
        row = connection.execute(
            "SELECT data_origin FROM telemetry_buckets_15m LIMIT 1"
        ).fetchone()
        if row is None:
            with closing(sqlite3.connect(database_path, timeout=5)) as origin_connection:
                origin = _database_origin(origin_connection)
        else:
            origin = row[0]
        for decision in decisions.values():
            connection.execute(
                """
                INSERT INTO short_window_decisions (
                    data_origin, window_start_utc, window_end_utc, trading_date,
                    session_phase, slot_start_local, metric, readiness_state,
                    status, sample_count, coverage_pct, target_median,
                    baseline_median, baseline_mad, robust_scale, score,
                    high_score, low_score, score_threshold, selected_bucket_count,
                    drift_confirmed, explanation, scoring_version, decided_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?, ?, ?, ?)
                ON CONFLICT(data_origin, window_start_utc, metric, scoring_version)
                DO UPDATE SET
                    status = excluded.status,
                    readiness_state = excluded.readiness_state,
                    sample_count = excluded.sample_count,
                    coverage_pct = excluded.coverage_pct,
                    target_median = excluded.target_median,
                    baseline_median = excluded.baseline_median,
                    baseline_mad = excluded.baseline_mad,
                    robust_scale = excluded.robust_scale,
                    score = excluded.score,
                    high_score = excluded.high_score,
                    low_score = excluded.low_score,
                    selected_bucket_count = excluded.selected_bucket_count,
                    drift_confirmed = excluded.drift_confirmed,
                    explanation = excluded.explanation,
                    decided_at_utc = excluded.decided_at_utc
                """,
                (
                    origin,
                    decision.window_start_utc,
                    decision.window_end_utc,
                    decision.trading_date,
                    decision.session_phase,
                    decision.slot_start_local,
                    decision.metric,
                    decision.readiness_state,
                    decision.status,
                    decision.sample_count,
                    decision.coverage_pct,
                    decision.target_median,
                    decision.baseline_median,
                    decision.baseline_mad,
                    decision.robust_scale,
                    decision.score,
                    decision.high_score,
                    decision.low_score,
                    decision.threshold,
                    decision.selected_bucket_count,
                    int(decision.drift_confirmed),
                    decision.explanation,
                    SHORT_SCORING_VERSION,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )


def process_completed_short_windows(
    database_path: str,
    *,
    now: datetime | None = None,
    minimum_coverage: float = SHORT_MINIMUM_COVERAGE,
    only_latest: bool = False,
) -> int:
    """Evaluate each newly completed five-minute window exactly once."""
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        row = connection.execute(
            "SELECT MAX(timestamp_utc) FROM telemetry_samples"
        ).fetchone()
        if row is None or row[0] is None:
            return 0
        latest = datetime.fromisoformat(row[0]).astimezone(timezone.utc)
        origin = _database_origin(connection)
        dates = [
            item[0]
            for item in connection.execute(
                """
                SELECT local_date FROM market_calendar_dates
                WHERE is_trading_day = 1 ORDER BY local_date
                """
            )
        ]
    latest_complete_end = datetime.fromtimestamp(
        math.floor(
            min(current_time.timestamp(), (latest + timedelta(seconds=1)).timestamp())
            / SHORT_WINDOW_SECONDS
        )
        * SHORT_WINDOW_SECONDS,
        timezone.utc,
    )
    configs = metric_scoring_configs_from_environment()
    processed = 0
    for local_date in dates:
        day = date.fromisoformat(local_date)
        for quarter_start in trading_bucket_starts(day):
            for offset in (0, 5, 10):
                window_start = quarter_start + timedelta(minutes=offset)
                window_end = window_start + timedelta(seconds=SHORT_WINDOW_SECONDS)
                if only_latest and window_end != latest_complete_end:
                    continue
                if window_end > current_time or window_end > latest + timedelta(seconds=1):
                    continue
                with closing(sqlite3.connect(database_path, timeout=5)) as connection:
                    exists = connection.execute(
                        """
                        SELECT COUNT(*) FROM short_window_decisions
                        WHERE data_origin = ? AND window_start_utc = ?
                        """,
                        (origin, window_start.isoformat()),
                    ).fetchone()[0]
                if exists == len(configs):
                    continue
                decisions = evaluate_short_window(
                    database_path,
                    window_end,
                    minimum_coverage=minimum_coverage,
                    configs=configs,
                )
                for metric, decision in decisions.items():
                    previous_start = (
                        window_start - timedelta(seconds=SHORT_WINDOW_SECONDS)
                    ).isoformat()
                    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
                        previous = connection.execute(
                            """
                            SELECT status, window_start_utc, window_end_utc,
                                   high_score, low_score
                            FROM short_window_decisions
                            WHERE data_origin = ? AND window_start_utc = ?
                              AND metric = ? AND session_phase = ?
                            ORDER BY decided_at_utc DESC LIMIT 1
                            """,
                            (origin, previous_start, metric, decision.session_phase),
                        ).fetchone()
                    if previous is not None:
                        prior = replace(
                            decision,
                            status=previous[0],
                            window_start_utc=previous[1],
                            window_end_utc=previous[2],
                            high_score=previous[3],
                            low_score=previous[4],
                        )
                        decisions[metric] = replace(
                            decision,
                            drift_confirmed=confirm_gradual_drift(
                                [prior, decision], minimum_consecutive=2
                            ),
                        )
                persist_short_window_decisions(database_path, decisions)
                processed += 1
    return processed
