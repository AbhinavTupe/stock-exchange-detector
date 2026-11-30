"""Isolated Phase 4.5 composite CPU residual scoring candidate."""

from collections import deque
import math
import statistics
from typing import Iterable

from telemetry.anomaly_candidates import calibrated_upper_threshold

RESIDUAL_WINDOW_SIZE = 5
HISTORY_SIZE = RESIDUAL_WINDOW_SIZE - 1


def composite_positive_residual_score(
    current_residual: float,
    previous_residuals: Iterable[float],
    window_size: int = RESIDUAL_WINDOW_SIZE,
) -> float:
    """Score current residual against a causal window that includes the current value.

    The window is the current positive residual plus up to ``window_size - 1``
    most-recent prior positive residuals. A partial window is used during warm-up.
    """
    if window_size < 1:
        raise ValueError("Residual window size must be at least one.")
    current = _positive_finite(current_residual)
    previous = [_positive_finite(value) for value in previous_residuals]
    prior = previous[-(window_size - 1) :] if window_size > 1 else []
    window = [*prior, current]
    return max(current, float(statistics.median(window)))


def admit_residual(
    history: deque[float],
    residual: float,
    *,
    suspected: bool,
    flagged: bool,
    injected: bool,
) -> bool:
    """Append a residual only when its observation is eligible for future scores."""
    value = _positive_finite(residual)
    if suspected or flagged or injected:
        return False
    history.append(value)
    return True


def calibrate_composite_threshold(
    clean_validation_scores: Iterable[float],
    target_false_positive_rate: float = 0.01,
) -> float:
    """Calibrate a global threshold from clean validation scores only."""
    values = [_positive_finite(value) for value in clean_validation_scores]
    return calibrated_upper_threshold(values, target_false_positive_rate)


class CompositeResidualCpuForecastCandidate:
    """Threshold a max-of-current-and-rolling-median CPU residual score."""

    def __init__(self) -> None:
        self.threshold: float | None = None

    def calibrate(self, clean_validation_scores: Iterable[float]) -> float:
        self.threshold = calibrate_composite_threshold(clean_validation_scores)
        return self.threshold

    def score(
        self, current_residual: float, previous_residuals: Iterable[float]
    ) -> float:
        return composite_positive_residual_score(
            current_residual, previous_residuals
        )

    def is_anomaly(self, score: float) -> bool:
        if self.threshold is None:
            raise RuntimeError("Composite candidate has not been calibrated.")
        return score > self.threshold


def _positive_finite(value: float) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Residual scores must be finite.")
    return max(0.0, result)
