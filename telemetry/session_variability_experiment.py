"""Evaluation-only detector using session-specific CPU variability estimates."""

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
    MAD_THRESHOLD_MULTIPLIER,
    MINIMUM_THRESHOLD_PCT,
    SCORE_SCALE_MULTIPLIER,
    SUSTAINED_RESIDUAL_THRESHOLD_FRACTION,
    SUSTAINED_RESIDUAL_WINDOW,
    CpuAnomalyDetector,
    DetectionResult,
)
from telemetry.generator import TelemetrySample, generate_sample

SessionVariability: TypeAlias = dict[str, float]

DEVELOPMENT_SEEDS = (21027, 21028, 21029)
VALIDATION_SEEDS = (93047111, 93047112, 93047113, 93047114, 93047115)
REFERENCE_DAYS = 56
REFERENCE_STEP_MINUTES = 15
REFERENCE_SEED = 20261030
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
SESSION_WINDOWS = {
    "weekday_opening": (time(9, 15), time(10, 0)),
    "weekday_midday": (time(12, 30), time(14, 0)),
    "weekday_closing": (time(14, 30), time(15, 30)),
}


def select_session(sample: TelemetrySample) -> str | None:
    if sample.workload_context.get("workload_profile") != "weekday_market_session":
        return None
    local_timestamp = sample.timestamp.astimezone(INDIA_TIMEZONE)
    if local_timestamp.weekday() >= 5:
        return None
    local_time = local_timestamp.time().replace(tzinfo=None)
    return next(
        (
            name
            for name, (start, end) in SESSION_WINDOWS.items()
            if start <= local_time < end
        ),
        None,
    )


def build_session_mads(
    market_sessions: tuple[SessionWindow, ...],
    *,
    end_time: datetime,
) -> SessionVariability:
    """Estimate each session's MAD from deterministic synthetic reference data."""
    if end_time.tzinfo is None or end_time.utcoffset() is None:
        raise ValueError("Reference end time must be timezone-aware.")

    values_by_session: dict[str, list[float]] = {
        name: [] for name in SESSION_WINDOWS
    }
    end_utc = end_time.astimezone(timezone.utc)
    timestamp = end_utc - timedelta(days=REFERENCE_DAYS)
    rng = random.Random(REFERENCE_SEED)
    step = timedelta(minutes=REFERENCE_STEP_MINUTES)

    while timestamp < end_utc:
        local_timestamp = timestamp.astimezone(INDIA_TIMEZONE)
        if local_timestamp.weekday() < 5:
            local_time = local_timestamp.time().replace(tzinfo=None)
            session = next(
                (
                    name
                    for name, (start, end) in SESSION_WINDOWS.items()
                    if start <= local_time < end
                ),
                None,
            )
            if session is not None:
                sample = generate_sample(timestamp, market_sessions, rng=rng)
                values_by_session[session].append(sample.cpu_utilization_pct)
        timestamp += step

    if any(not values for values in values_by_session.values()):
        raise ValueError("Reference period did not populate every session.")

    mads = {}
    for session, values in values_by_session.items():
        median = statistics.median(values)
        mads[session] = statistics.median(
            abs(value - median) for value in values
        )
    return mads


class SessionVariabilityDetector:
    """Apply per-session MAD thresholds while retaining the shared CPU median."""

    def __init__(
        self,
        detector: CpuAnomalyDetector,
        session_mads: SessionVariability,
    ) -> None:
        if not set(SESSION_WINDOWS).issubset(session_mads):
            raise ValueError("A variability estimate is required for every session.")
        if any(value < 0 for value in session_mads.values()):
            raise ValueError("MAD estimates cannot be negative.")
        self._detector = detector
        self._session_mads = dict(session_mads)
        self._suspect_residuals: dict[str, deque[float]] = {}
        self._last_session: str | None = None
        self._pending_base_result: tuple[datetime, DetectionResult] | None = None

    def evaluate(self, sample: TelemetrySample) -> DetectionResult:
        base_result = self._detector.evaluate(sample)
        session = select_session(sample)
        selection = session or base_result.context_key
        if selection != self._last_session:
            self._suspect_residuals.clear()
            self._last_session = selection
        self._pending_base_result = (sample.timestamp, base_result)

        if not base_result.baseline_ready or base_result.expected_cpu_pct is None:
            return base_result

        mad = (
            self._session_mads[session]
            if session is not None
            else self._shared_mad(base_result.context_key)
        )
        threshold = max(MAD_THRESHOLD_MULTIPLIER * mad, MINIMUM_THRESHOLD_PCT)
        residual = sample.cpu_utilization_pct - base_result.expected_cpu_pct
        score_scale = max(SCORE_SCALE_MULTIPLIER * mad, 1.0)
        score = max(0.0, residual) / score_scale
        point_anomaly = residual > threshold

        history = self._suspect_residuals.setdefault(
            selection, deque(maxlen=BASELINE_WINDOW_SIZE)
        )
        sustained_limit = threshold * SUSTAINED_RESIDUAL_THRESHOLD_FRACTION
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
                f"CPU residual {residual:.2f} points exceeded the {selection} "
                f"variability threshold {threshold:.2f} points (score {score:.2f})."
            )
        else:
            severity = "normal"
            explanation = (
                f"CPU residual {residual:.2f} points is within the {selection} "
                f"variability threshold {threshold:.2f} points."
            )

        return replace(
            base_result,
            residual_pct=round(residual, 2),
            dynamic_threshold_pct=round(threshold, 2),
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
        self._pending_base_result = None
        base_result = pending[1]
        if detection.is_anomaly or base_result.is_anomaly:
            return
        self._detector.update_baseline(sample, base_result)

    def export_state(self) -> dict[str, list[float]]:
        return self._detector.export_state()

    def _shared_mad(self, context_key: str) -> float:
        values = self._detector.export_state()[context_key]
        median = statistics.median(values)
        return statistics.median(abs(value - median) for value in values)


def with_session_variability(
    detector: CpuAnomalyDetector,
    session_mads: SessionVariability,
) -> SessionVariabilityDetector:
    return SessionVariabilityDetector(detector, session_mads)
