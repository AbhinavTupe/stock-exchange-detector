"""Evaluation-only intraday expected-CPU experiment."""

from collections import deque
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
import random
import statistics
from typing import TypeAlias
from zoneinfo import ZoneInfo

from telemetry.config import SessionWindow
from telemetry.detector import (
    BASELINE_WINDOW_SIZE,
    SCORE_SCALE_MULTIPLIER,
    SUSTAINED_RESIDUAL_THRESHOLD_FRACTION,
    SUSTAINED_RESIDUAL_WINDOW,
    CpuAnomalyDetector,
    DetectionResult,
)
from telemetry.generator import TelemetrySample, generate_sample

IntradayMedians: TypeAlias = dict[str, float]

DEVELOPMENT_SEEDS = (21027, 21028, 21029)
VALIDATION_SEEDS = (93047011, 93047012, 93047013, 93047014, 93047015)
INTRADAY_REFERENCE_DAYS = 56
INTRADAY_REFERENCE_STEP_MINUTES = 15
INTRADAY_REFERENCE_SEED = 20261030
INTRADAY_WINDOWS = {
    "weekday_opening": (time(9, 15), time(10, 0)),
    "weekday_midday": (time(12, 30), time(14, 0)),
    "weekday_closing": (time(14, 30), time(15, 30)),
}
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")


def select_intraday_profile(sample: TelemetrySample) -> str | None:
    """Return a market intraday profile, or None for shared-profile fallback."""
    context = sample.workload_context
    if context.get("workload_profile") != "weekday_market_session":
        return None

    local_timestamp = sample.timestamp.astimezone(INDIA_TIMEZONE)
    if local_timestamp.weekday() >= 5:
        return None

    local_time = local_timestamp.time().replace(tzinfo=None)
    for profile, (start, end) in INTRADAY_WINDOWS.items():
        if start <= local_time < end:
            return profile
    return None


def build_intraday_medians(
    market_sessions: tuple[SessionWindow, ...],
    *,
    end_time: datetime,
) -> IntradayMedians:
    """Build deterministic synthetic reference medians for fixed session windows."""
    if end_time.tzinfo is None or end_time.utcoffset() is None:
        raise ValueError("Reference end time must be timezone-aware.")

    histories: dict[str, list[float]] = {
        profile: [] for profile in INTRADAY_WINDOWS
    }
    end_utc = end_time.astimezone(timezone.utc)
    start_utc = end_utc - timedelta(days=INTRADAY_REFERENCE_DAYS)
    timestamp = start_utc
    step = timedelta(minutes=INTRADAY_REFERENCE_STEP_MINUTES)
    rng = random.Random(INTRADAY_REFERENCE_SEED)

    while timestamp < end_utc:
        local_timestamp = timestamp.astimezone(INDIA_TIMEZONE)
        if local_timestamp.weekday() < 5:
            profile = next(
                (
                    name
                    for name, (start, end) in INTRADAY_WINDOWS.items()
                    if start
                    <= local_timestamp.time().replace(tzinfo=None)
                    < end
                ),
                None,
            )
            if profile is not None:
                sample = generate_sample(timestamp, market_sessions, rng=rng)
                histories[profile].append(sample.cpu_utilization_pct)
        timestamp += step

    if any(not values for values in histories.values()):
        raise ValueError("Intraday reference period did not populate every session.")
    return {
        profile: statistics.median(values)
        for profile, values in histories.items()
    }


class IntradayMedianDetector:
    """Overlay intraday medians without modifying the base detector."""

    def __init__(
        self,
        detector: CpuAnomalyDetector,
        intraday_medians: IntradayMedians,
    ) -> None:
        if not set(INTRADAY_WINDOWS).issubset(intraday_medians):
            raise ValueError("An expected CPU median is required for every session.")
        self._detector = detector
        self._intraday_medians = dict(intraday_medians)
        self._suspect_residuals: dict[str, deque[float]] = {}
        self._last_selection: str | None = None
        self._pending_base_result: tuple[datetime, DetectionResult] | None = None

    def evaluate(self, sample: TelemetrySample) -> DetectionResult:
        base_result = self._detector.evaluate(sample)
        profile = select_intraday_profile(sample)
        selection = profile or base_result.context_key
        if selection != self._last_selection:
            self._suspect_residuals.clear()
            self._last_selection = selection

        self._pending_base_result = (sample.timestamp, base_result)
        if not base_result.baseline_ready or base_result.expected_cpu_pct is None:
            return base_result

        expected = (
            self._intraday_medians[profile]
            if profile is not None
            else base_result.expected_cpu_pct
        )
        residual = sample.cpu_utilization_pct - expected
        threshold = base_result.dynamic_threshold_pct
        if threshold is None:
            return base_result

        baseline = self._detector.export_state()[base_result.context_key]
        shared_median = statistics.median(baseline)
        shared_mad = statistics.median(
            abs(value - shared_median) for value in baseline
        )
        score_scale = max(SCORE_SCALE_MULTIPLIER * shared_mad, 1.0)
        score = max(0.0, residual) / score_scale
        point_anomaly = residual > threshold

        history = self._suspect_residuals.setdefault(
            selection, deque(maxlen=BASELINE_WINDOW_SIZE)
        )
        sustained_limit = (
            threshold * SUSTAINED_RESIDUAL_THRESHOLD_FRACTION
        )
        history.append(min(max(residual, -threshold), sustained_limit))
        recent = list(history)[-SUSTAINED_RESIDUAL_WINDOW:]
        sustained_anomaly = (
            len(recent) >= SUSTAINED_RESIDUAL_WINDOW
            and residual > sustained_limit
            and statistics.median(recent) >= sustained_limit
        )
        is_anomaly = point_anomaly or sustained_anomaly

        if is_anomaly:
            severity = "critical" if score >= 6 else "high" if score >= 3 else "medium"
            explanation = (
                f"CPU residual {residual:.2f} points from {selection} expected "
                f"value {expected:.2f}% exceeded the shared adaptive MAD "
                f"threshold {threshold:.2f} points (score {score:.2f})."
            )
        else:
            severity = "normal"
            explanation = (
                f"CPU {sample.cpu_utilization_pct:.2f}% is within the {selection} "
                f"expected value {expected:.2f}% and shared adaptive threshold "
                f"{threshold:.2f} points."
            )

        return replace(
            base_result,
            expected_cpu_pct=round(expected, 2),
            residual_pct=round(residual, 2),
            anomaly_score=round(score, 2),
            severity=severity,
            explanation=explanation,
            is_anomaly=is_anomaly,
        )

    def update_baseline(
        self, sample: TelemetrySample, detection: DetectionResult
    ) -> None:
        pending = self._pending_base_result
        if pending is None or pending[0] != sample.timestamp:
            raise ValueError("Evaluate the sample before updating its baseline.")
        base_result = pending[1]
        self._pending_base_result = None
        if detection.is_anomaly or base_result.is_anomaly:
            return
        self._detector.update_baseline(sample, base_result)

    def export_state(self) -> dict[str, list[float]]:
        return self._detector.export_state()


def with_intraday_medians(
    detector: CpuAnomalyDetector,
    intraday_medians: IntradayMedians,
) -> IntradayMedianDetector:
    return IntradayMedianDetector(detector, intraday_medians)
