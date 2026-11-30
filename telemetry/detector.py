"""Context-aware robust CPU anomaly detection."""

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import logging
import math
import random
import statistics
from typing import Mapping, TypeAlias

from telemetry.config import SessionWindow
from telemetry.generator import INDIA_TIMEZONE, TelemetrySample, generate_sample
from telemetry.market_calendar_2026 import (
    CALENDAR_SOURCE,
    market_calendar_2026_dates,
)

BaselineState: TypeAlias = dict[str, list[float]]

LOGGER = logging.getLogger(__name__)

REFERENCE_PERIOD_DAYS = 56
REFERENCE_STEP_MINUTES = 15
MINIMUM_BASELINE_SAMPLES = 100
BASELINE_WINDOW_SIZE = 512
MAD_THRESHOLD_MULTIPLIER = 2.25
MINIMUM_THRESHOLD_PCT = 2.0
SCORE_SCALE_MULTIPLIER = 1.4826
SUSTAINED_RESIDUAL_WINDOW = 12
SUSTAINED_RESIDUAL_THRESHOLD_FRACTION = 0.60
BASELINE_QUARANTINE_SAMPLES = 60
RESIDUAL_HISTORY_MAX_AGE_SECONDS = 60
REFERENCE_CONTEXTS = (
    "weekday_market_opening",
    "weekday_market_midday",
    "weekday_market_closing",
    "weekday_off_session",
    "weekend",
)
SESSION_CONTEXTS = {
    "opening": "weekday_market_opening",
    "midday": "weekday_market_midday",
    "active_trading": "weekday_market_midday",
    "closing": "weekday_market_closing",
}


class ReferenceBaselineState(dict[str, list[float]]):
    def __init__(
        self,
        histories: Mapping[str, list[float]],
        *,
        readiness: Mapping[str, bool],
        readiness_reasons: Mapping[str, str],
        observation_counts: Mapping[str, int],
        reference_start_utc: datetime,
        reference_end_utc: datetime,
        calendar_source: str,
    ) -> None:
        super().__init__(histories)
        self.readiness = dict(readiness)
        self.readiness_reasons = dict(readiness_reasons)
        self.observation_counts = dict(observation_counts)
        self.reference_start_utc = reference_start_utc
        self.reference_end_utc = reference_end_utc
        self.calendar_source = calendar_source


@dataclass(frozen=True)
class DetectionResult:
    context_key: str
    expected_cpu_pct: float | None
    residual_pct: float | None
    dynamic_threshold_pct: float | None
    anomaly_score: float | None
    severity: str
    explanation: str
    baseline_ready: bool
    is_anomaly: bool


def workload_context_key(context: dict[str, object]) -> str:
    profile = context.get("workload_profile")
    if not isinstance(profile, str):
        raise ValueError("Telemetry workload context must include a workload_profile.")
    if profile == "weekday_market_session":
        phase = context.get("session_phase")
        context_key = SESSION_CONTEXTS.get(phase) if isinstance(phase, str) else None
        if context_key is None:
            raise ValueError(
                "Weekday market telemetry must include a supported session_phase."
            )
        return context_key
    return profile


def build_reference_baselines(
    market_sessions: tuple[SessionWindow, ...],
    *,
    end_time: datetime | None = None,
    calendar_dates: Mapping[date, bool] | None = None,
    calendar_source: str | None = None,
) -> ReferenceBaselineState:
    """Build synthetic CPU references from a calendar-validated 56-day window."""
    end = end_time or datetime.now(timezone.utc)
    if end.tzinfo is None or end.utcoffset() is None:
        raise ValueError("Reference end time must be timezone-aware.")
    end_utc = end.astimezone(timezone.utc)
    start = end_utc - timedelta(days=REFERENCE_PERIOD_DAYS)
    selected_calendar = (
        market_calendar_2026_dates()
        if calendar_dates is None
        else dict(calendar_dates)
    )
    effective_calendar_source = calendar_source or (
        CALENDAR_SOURCE if calendar_dates is None else "supplied market calendar"
    )
    first_local_date = start.astimezone(INDIA_TIMEZONE).date()
    last_local_date = (end_utc - timedelta(microseconds=1)).astimezone(
        INDIA_TIMEZONE
    ).date()
    required_dates: list[date] = []
    current_date = first_local_date
    while current_date <= last_local_date:
        required_dates.append(current_date)
        current_date += timedelta(days=1)
    missing_dates = [
        value for value in required_dates if value not in selected_calendar
    ]

    histories: dict[str, list[float]] = {
        context: [] for context in REFERENCE_CONTEXTS
    }
    observation_counts = {context: 0 for context in REFERENCE_CONTEXTS}
    rng = random.Random(20261030)
    timestamp = start
    step = timedelta(minutes=REFERENCE_STEP_MINUTES)
    seen_timestamps: set[datetime] = set()

    while timestamp < end_utc:
        sample = generate_sample(timestamp, market_sessions, rng=rng)
        if sample.timestamp in seen_timestamps:
            timestamp += step
            continue
        seen_timestamps.add(sample.timestamp)

        sample_date = sample.timestamp.astimezone(INDIA_TIMEZONE).date()
        trading_day = selected_calendar.get(sample_date)
        if trading_day is None:
            timestamp += step
            continue

        context = sample.workload_context
        profile = context.get("workload_profile")
        if profile == "weekend":
            context_key = "weekend" if sample_date.weekday() >= 5 else None
        elif profile == "weekday_off_session":
            context_key = (
                "weekday_off_session"
                if trading_day and sample_date.weekday() < 5
                else None
            )
        elif profile == "weekday_market_session":
            phase = context.get("session_phase")
            context_key = (
                SESSION_CONTEXTS.get(phase)
                if trading_day and isinstance(phase, str)
                else None
            )
        else:
            raise ValueError(f"Unsupported reference workload profile: {profile!r}")

        if context_key is not None:
            cpu = sample.cpu_utilization_pct
            if (
                isinstance(cpu, (int, float))
                and math.isfinite(cpu)
                and 0 <= cpu <= 100
            ):
                histories[context_key].append(float(cpu))
                observation_counts[context_key] += 1
        timestamp += step

    coverage_complete = not missing_dates
    readiness: dict[str, bool] = {}
    readiness_reasons: dict[str, str] = {}
    for context in REFERENCE_CONTEXTS:
        reasons = []
        if missing_dates:
            reasons.append(
                "Market calendar coverage is missing "
                f"{len(missing_dates)} date(s), including "
                f"{missing_dates[0].isoformat()}."
            )
        if observation_counts[context] < MINIMUM_BASELINE_SAMPLES:
            reasons.append(
                f"Only {observation_counts[context]} valid reference observations; "
                f"{MINIMUM_BASELINE_SAMPLES} are required."
            )
        readiness[context] = coverage_complete and (
            observation_counts[context] >= MINIMUM_BASELINE_SAMPLES
        )
        readiness_reasons[context] = (
            "Ready from calendar-filtered synthetic reference observations."
            if readiness[context]
            else " ".join(reasons)
        )
        if not readiness[context]:
            LOGGER.warning(
                "CPU baseline context %s is NOT_READY: %s",
                context,
                readiness_reasons[context],
            )

    bounded_histories = {
        context: list(deque(values, maxlen=BASELINE_WINDOW_SIZE))
        for context, values in histories.items()
    }
    return ReferenceBaselineState(
        bounded_histories,
        readiness=readiness,
        readiness_reasons=readiness_reasons,
        observation_counts=observation_counts,
        reference_start_utc=start,
        reference_end_utc=end_utc,
        calendar_source=effective_calendar_source,
    )

class CpuAnomalyDetector:
    def __init__(
        self,
        baseline_state: BaselineState,
        *,
        minimum_samples: int = MINIMUM_BASELINE_SAMPLES,
        window_size: int = BASELINE_WINDOW_SIZE,
        residual_history: dict[str, list[float]] | None = None,
        configuration: dict[str, float | int] | None = None,
        baseline_quarantine: dict[str, list[float]] | None = None,
        last_evaluation_timestamps: dict[str, str] | None = None,
        suspect_residual_history: dict[str, list[float]] | None = None,
    ) -> None:
        configuration = configuration or {}
        minimum_samples = int(configuration.get("minimum_samples", minimum_samples))
        window_size = int(configuration.get("window_size", window_size))
        threshold_multiplier = float(
            configuration.get(
                "mad_threshold_multiplier", MAD_THRESHOLD_MULTIPLIER
            )
        )
        minimum_threshold_pct = float(
            configuration.get("minimum_threshold_pct", MINIMUM_THRESHOLD_PCT)
        )
        score_scale_multiplier = float(
            configuration.get("score_scale_multiplier", SCORE_SCALE_MULTIPLIER)
        )
        sustained_residual_window = int(
            configuration.get(
                "sustained_residual_window", SUSTAINED_RESIDUAL_WINDOW
            )
        )
        sustained_residual_threshold_fraction = float(
            configuration.get(
                "sustained_residual_threshold_fraction",
                SUSTAINED_RESIDUAL_THRESHOLD_FRACTION,
            )
        )
        baseline_quarantine_samples = int(
            configuration.get(
                "baseline_quarantine_samples", BASELINE_QUARANTINE_SAMPLES
            )
        )
        residual_history_max_age_seconds = float(
            configuration.get(
                "residual_history_max_age_seconds",
                RESIDUAL_HISTORY_MAX_AGE_SECONDS,
            )
        )
        if minimum_samples < 1:
            raise ValueError("minimum_samples must be at least 1.")
        if window_size < minimum_samples:
            raise ValueError("window_size must be at least minimum_samples.")
        if threshold_multiplier <= 0 or minimum_threshold_pct <= 0:
            raise ValueError("Detector thresholds must be positive.")
        if score_scale_multiplier <= 0:
            raise ValueError("score_scale_multiplier must be positive.")
        if sustained_residual_window < 1:
            raise ValueError("sustained_residual_window must be at least 1.")
        if not 0 < sustained_residual_threshold_fraction < 1:
            raise ValueError(
                "sustained_residual_threshold_fraction must be between 0 and 1."
            )
        if baseline_quarantine_samples < 1:
            raise ValueError("baseline_quarantine_samples must be at least 1.")
        if residual_history_max_age_seconds <= 0:
            raise ValueError("residual_history_max_age_seconds must be positive.")
        self._minimum_samples = minimum_samples
        self._window_size = window_size
        self._mad_threshold_multiplier = threshold_multiplier
        self._minimum_threshold_pct = minimum_threshold_pct
        self._score_scale_multiplier = score_scale_multiplier
        self._sustained_residual_window = sustained_residual_window
        self._sustained_residual_threshold_fraction = (
            sustained_residual_threshold_fraction
        )
        self._baseline_quarantine_samples = baseline_quarantine_samples
        self._residual_history_max_age_seconds = residual_history_max_age_seconds
        self._baseline_state = {
            key: deque(values, maxlen=window_size)
            for key, values in baseline_state.items()
        }
        self._residual_history = {
            key: deque(values, maxlen=window_size)
            for key, values in (residual_history or {}).items()
        }
        self._suspect_residual_history = {
            key: deque(values, maxlen=window_size)
            for key, values in (suspect_residual_history or {}).items()
        }
        self._baseline_quarantine = {
            key: deque(values, maxlen=baseline_quarantine_samples)
            for key, values in (baseline_quarantine or {}).items()
        }
        self._last_evaluation_timestamps = dict(last_evaluation_timestamps or {})
        self._reference_readiness = dict(
            getattr(baseline_state, "readiness", {})
        )
        self._reference_readiness_reasons = dict(
            getattr(baseline_state, "readiness_reasons", {})
        )
        self._reference_blocked_contexts = {
            context for context, ready in self._reference_readiness.items() if not ready
        }

    def evaluate(self, sample: TelemetrySample) -> DetectionResult:
        context_key = workload_context_key(sample.workload_context)
        previous_timestamp = self._last_evaluation_timestamps.get(context_key)
        if previous_timestamp is not None:
            previous_time = datetime.fromisoformat(previous_timestamp)
            if (
                sample.timestamp - previous_time
            ).total_seconds() > self._residual_history_max_age_seconds:
                self._residual_history.pop(context_key, None)
                self._suspect_residual_history.pop(context_key, None)
                self._baseline_quarantine.pop(context_key, None)
        self._last_evaluation_timestamps[context_key] = sample.timestamp.isoformat()
        history = self._baseline_state.setdefault(
            context_key, deque(maxlen=self._window_size)
        )
        if context_key in self._reference_blocked_contexts:
            reason = self._reference_readiness_reasons.get(
                context_key, "Reference data or market-calendar coverage is insufficient."
            )
            return DetectionResult(
                context_key=context_key,
                expected_cpu_pct=None,
                residual_pct=None,
                dynamic_threshold_pct=None,
                anomaly_score=None,
                severity="warmup",
                explanation=f"CPU reference baseline is NOT_READY: {reason}",
                baseline_ready=False,
                is_anomaly=False,
            )
        if len(history) < self._minimum_samples:
            return DetectionResult(
                context_key=context_key,
                expected_cpu_pct=None,
                residual_pct=None,
                dynamic_threshold_pct=None,
                anomaly_score=None,
                severity="warmup",
                explanation=(
                    f"CPU baseline warming for {context_key}: "
                    f"{len(history) + 1}/{self._minimum_samples} reference samples."
                ),
                baseline_ready=False,
                is_anomaly=False,
            )

        expected = statistics.median(history)
        absolute_deviations = [abs(value - expected) for value in history]
        mad = statistics.median(absolute_deviations)
        threshold = max(self._mad_threshold_multiplier * mad, self._minimum_threshold_pct)
        residual = sample.cpu_utilization_pct - expected
        score_scale = max(self._score_scale_multiplier * mad, 1.0)
        score = max(0.0, residual) / score_scale
        suspect_history = self._suspect_residual_history.setdefault(
            context_key, deque(maxlen=self._window_size)
        )
        point_anomaly = residual > threshold
        sustained_limit = threshold * self._sustained_residual_threshold_fraction
        bounded_residual = min(max(residual, -threshold), sustained_limit)
        suspect_history.append(bounded_residual)
        candidate_residuals = list(suspect_history)
        sustained_residual = (
            len(candidate_residuals) >= self._sustained_residual_window
            and residual > sustained_limit
            and statistics.median(
                candidate_residuals[-self._sustained_residual_window :]
            )
            >= sustained_limit
        )
        is_anomaly = point_anomaly or sustained_residual

        if is_anomaly:
            self._baseline_quarantine.pop(context_key, None)
            if score >= 6.0:
                severity = "critical"
            elif score >= 3.0:
                severity = "high"
            else:
                severity = "medium"
            if point_anomaly:
                explanation = (
                    f"CPU {sample.cpu_utilization_pct:.2f}% exceeded the "
                    f"{context_key} expected value {expected:.2f}% by "
                    f"{residual:.2f} percentage points; the adaptive MAD "
                    f"threshold is {threshold:.2f} points (score {score:.2f})."
                )
            else:
                rolling_residual = statistics.median(
                    candidate_residuals[-self._sustained_residual_window :]
                )
                explanation = (
                    f"Sustained positive CPU shift in {context_key}: the rolling "
                    f"{self._sustained_residual_window}-sample median residual "
                    f"{rolling_residual:.2f} points exceeded "
                    f"{self._sustained_residual_threshold_fraction:.0%} of the "
                    f"adaptive MAD threshold {threshold:.2f} points "
                    f"(score {score:.2f})."
                )
        else:
            severity = "normal"
            explanation = (
                f"CPU {sample.cpu_utilization_pct:.2f}% is within the {context_key} "
                f"expected value {expected:.2f}% and adaptive threshold "
                f"{threshold:.2f} points."
            )

        return DetectionResult(
            context_key=context_key,
            expected_cpu_pct=round(expected, 2),
            residual_pct=round(residual, 2),
            dynamic_threshold_pct=round(threshold, 2),
            anomaly_score=round(score, 2),
            severity=severity,
            explanation=explanation,
            baseline_ready=True,
            is_anomaly=is_anomaly,
        )

    def update_baseline(
        self, sample: TelemetrySample, detection: DetectionResult
    ) -> None:
        if detection.is_anomaly:
            raise ValueError("Flagged observations cannot update the CPU baseline.")
        if sample.workload_context.get("anomaly_injected") is True:
            raise ValueError("Injected observations cannot update the CPU baseline.")
        context_key = workload_context_key(sample.workload_context)
        if context_key in self._reference_blocked_contexts:
            return
        if context_key != detection.context_key:
            raise ValueError("Detection context does not match the telemetry sample.")
        baseline = self._baseline_state.setdefault(
            context_key, deque(maxlen=self._window_size)
        )
        if detection.baseline_ready:
            quarantine = self._baseline_quarantine.setdefault(
                context_key,
                deque(maxlen=self._baseline_quarantine_samples),
            )
            quarantine.append(sample.cpu_utilization_pct)
            if len(quarantine) == self._baseline_quarantine_samples:
                baseline.append(quarantine.popleft())
            if detection.residual_pct is not None:
                self._residual_history.setdefault(
                    context_key, deque(maxlen=self._window_size)
                ).append(detection.residual_pct)
        else:
            baseline.append(sample.cpu_utilization_pct)

    def export_state(self) -> BaselineState:
        return {key: list(values) for key, values in self._baseline_state.items()}

    def export_residual_history(self) -> BaselineState:
        contexts = self._baseline_state.keys() | self._residual_history.keys()
        return {
            key: list(self._residual_history.get(key, ()))
            for key in contexts
        }

    def export_suspect_residual_history(self) -> BaselineState:
        contexts = self._baseline_state.keys() | self._suspect_residual_history.keys()
        return {
            key: list(self._suspect_residual_history.get(key, ()))
            for key in contexts
        }

    def export_baseline_quarantine(self) -> BaselineState:
        contexts = self._baseline_state.keys() | self._baseline_quarantine.keys()
        return {
            key: list(self._baseline_quarantine.get(key, ()))
            for key in contexts
        }

    def export_last_evaluation_timestamps(self) -> dict[str, str]:
        return dict(self._last_evaluation_timestamps)

    def export_configuration(self) -> dict[str, float | int]:
        return {
            "minimum_samples": self._minimum_samples,
            "window_size": self._window_size,
            "mad_threshold_multiplier": self._mad_threshold_multiplier,
            "minimum_threshold_pct": self._minimum_threshold_pct,
            "score_scale_multiplier": self._score_scale_multiplier,
            "sustained_residual_window": self._sustained_residual_window,
            "sustained_residual_threshold_fraction": (
                self._sustained_residual_threshold_fraction
            ),
            "baseline_quarantine_samples": self._baseline_quarantine_samples,
            "residual_history_max_age_seconds": (
                self._residual_history_max_age_seconds
            ),
        }
