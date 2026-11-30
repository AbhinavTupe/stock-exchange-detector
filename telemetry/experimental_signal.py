"""Isolated Candidate A residual-contrast signal for benchmark experiments."""

from collections import deque
from dataclasses import replace
from datetime import datetime
import statistics
from typing import TypeAlias

from telemetry.detector import CpuAnomalyDetector, DetectionResult
from telemetry.generator import TelemetrySample

CandidateState: TypeAlias = dict[str, object]

RECENT_WINDOW_SIZE = 12
REFERENCE_WINDOW_SIZE = 120
MINIMUM_RECENT_SAMPLES = 12
MINIMUM_REFERENCE_SAMPLES = 120
ROBUST_SCALE_FLOOR_PCT = 2.0
MAX_HISTORY_GAP_SECONDS = 60
RECOVERY_SAMPLES = 12
LOCKED_CUTOFF = 1.0


class CandidateADetector:
    """Adds a non-persistent experimental signal without altering Phase 2.4."""

    def __init__(
        self,
        detector: CpuAnomalyDetector,
        *,
        cutoff: float = LOCKED_CUTOFF,
        state: CandidateState | None = None,
    ) -> None:
        if cutoff <= 0:
            raise ValueError("Candidate A cutoff must be positive.")
        self.detector = detector
        self.cutoff = cutoff
        self._reference_residuals = self._build_reference_residuals()
        self._recent_residuals: dict[str, deque[float]] = {}
        self._last_timestamps: dict[str, datetime] = {}
        self._active_contexts: set[str] = set()
        self._recovery_counts: dict[str, int] = {}
        self._last_scores: dict[str, float | None] = {}
        if state is not None:
            self._restore_state(state)

    def _build_reference_residuals(self) -> dict[str, tuple[float, ...]]:
        reference: dict[str, tuple[float, ...]] = {}
        for context, values in self.detector.export_state().items():
            window = values[-REFERENCE_WINDOW_SIZE:]
            center = statistics.median(values)
            reference[context] = tuple(value - center for value in window)
        return reference

    def evaluate(self, sample: TelemetrySample) -> DetectionResult:
        result = self.detector.evaluate(sample)
        context = result.context_key
        timestamp = sample.timestamp
        previous_timestamp = self._last_timestamps.get(context)
        if previous_timestamp is not None and (
            timestamp - previous_timestamp
        ).total_seconds() > MAX_HISTORY_GAP_SECONDS:
            self._reset_recent_context(context)
        if self._last_timestamps and context not in self._last_timestamps:
            self._reset_all_recent_contexts()
        self._last_timestamps[context] = timestamp

        recent = self._recent_residuals.setdefault(
            context, deque(maxlen=RECENT_WINDOW_SIZE)
        )
        if result.residual_pct is not None:
            recent.append(result.residual_pct)

        score = self._score(context, recent)
        self._last_scores[context] = score
        triggered = score is not None and score > self.cutoff
        if triggered:
            self._active_contexts.add(context)
            self._recovery_counts[context] = 0
        elif context in self._active_contexts:
            recovery_count = self._recovery_counts.get(context, 0) + 1
            if recovery_count >= RECOVERY_SAMPLES:
                self._active_contexts.remove(context)
                self._recovery_counts.pop(context, None)
            else:
                self._recovery_counts[context] = recovery_count

        if triggered and not result.is_anomaly:
            return replace(
                result,
                severity="medium",
                explanation=(
                    f"{result.explanation} Candidate A recent/reference "
                    f"residual score {score:.2f} exceeded cutoff "
                    f"{self.cutoff:.2f}."
                ),
                is_anomaly=True,
            )
        return result

    def _score(
        self, context: str, recent: deque[float]
    ) -> float | None:
        reference = self._reference_residuals.get(context, ())
        if (
            len(recent) < MINIMUM_RECENT_SAMPLES
            or len(reference) < MINIMUM_REFERENCE_SAMPLES
        ):
            return None
        reference_median = statistics.median(reference)
        reference_mad = statistics.median(
            abs(value - reference_median) for value in reference
        )
        scale = max(1.4826 * reference_mad, ROBUST_SCALE_FLOOR_PCT)
        return (
            statistics.median(recent) - reference_median
        ) / scale

    def _reset_recent_context(self, context: str) -> None:
        self._recent_residuals.pop(context, None)
        self._active_contexts.discard(context)
        self._recovery_counts.pop(context, None)
        self._last_scores.pop(context, None)

    def _reset_all_recent_contexts(self) -> None:
        self._recent_residuals.clear()
        self._active_contexts.clear()
        self._recovery_counts.clear()
        self._last_scores.clear()

    def update_baseline(
        self, sample: TelemetrySample, detection: DetectionResult
    ) -> None:
        if detection.is_anomaly:
            raise ValueError(
                "Candidate-flagged observations cannot update the CPU baseline."
            )
        self.detector.update_baseline(sample, detection)

    def export_state(self) -> dict[str, list[float]]:
        return self.detector.export_state()

    def export_runtime_state(self) -> CandidateState:
        return {
            "cutoff": self.cutoff,
            "recent_residuals": {
                context: list(values)
                for context, values in self._recent_residuals.items()
            },
            "last_timestamps": {
                context: timestamp.isoformat()
                for context, timestamp in self._last_timestamps.items()
            },
            "active_contexts": sorted(self._active_contexts),
            "recovery_counts": dict(self._recovery_counts),
            "last_scores": dict(self._last_scores),
        }

    def _restore_state(self, state: CandidateState) -> None:
        if state.get("cutoff") != self.cutoff:
            raise ValueError("Candidate A state cutoff does not match configuration.")
        recent_state = state.get("recent_residuals", {})
        timestamp_state = state.get("last_timestamps", {})
        recovery_state = state.get("recovery_counts", {})
        score_state = state.get("last_scores", {})
        if not all(
            isinstance(value, dict)
            for value in (
                recent_state,
                timestamp_state,
                recovery_state,
                score_state,
            )
        ):
            raise ValueError("Candidate A runtime state is malformed.")
        self._recent_residuals = {
            context: deque(
                values[-RECENT_WINDOW_SIZE:], maxlen=RECENT_WINDOW_SIZE
            )
            for context, values in recent_state.items()
            if isinstance(context, str) and isinstance(values, list)
        }
        self._last_timestamps = {
            context: datetime.fromisoformat(timestamp)
            for context, timestamp in timestamp_state.items()
            if isinstance(context, str) and isinstance(timestamp, str)
        }
        active = state.get("active_contexts", [])
        if not isinstance(active, list) or not all(
            isinstance(context, str) for context in active
        ):
            raise ValueError("Candidate A active-context state is malformed.")
        self._active_contexts = set(active)
        self._recovery_counts = {
            context: count
            for context, count in recovery_state.items()
            if isinstance(context, str) and isinstance(count, int)
        }
        self._last_scores = {
            context: score
            for context, score in score_state.items()
            if isinstance(context, str)
            and (score is None or isinstance(score, (int, float)))
        }

    @classmethod
    def restore(
        cls,
        detector: CpuAnomalyDetector,
        state: CandidateState,
    ) -> "CandidateADetector":
        cutoff = state.get("cutoff")
        if not isinstance(cutoff, (int, float)):
            raise ValueError("Candidate A state is missing its cutoff.")
        return cls(detector, cutoff=float(cutoff), state=state)

    def last_score(self, context: str) -> float | None:
        return self._last_scores.get(context)
