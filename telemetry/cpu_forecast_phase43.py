"""Causal rolling-median CPU forecast candidate for Phase 4.3."""

from collections import deque
from typing import Sequence

import numpy as np

from telemetry.anomaly_candidates import (
    TARGET_VALIDATION_FALSE_POSITIVE_RATE,
    CpuForecastCandidate,
    calibrated_upper_threshold,
)

from telemetry.cpu_forecast_phase42 import RESIDUAL_WINDOW_SIZE


def rolling_positive_residual_medians(
    residuals: Sequence[float], window_size: int = RESIDUAL_WINDOW_SIZE
) -> np.ndarray:
    if window_size < 1:
        raise ValueError("Residual window size must be at least one.")
    if len(residuals) < window_size:
        return np.asarray([], dtype=np.float64)
    values = np.maximum(0.0, np.asarray(residuals, dtype=np.float64))
    return np.asarray(
        [
            float(np.median(values[index - window_size + 1 : index + 1]))
            for index in range(window_size - 1, len(values))
        ],
        dtype=np.float64,
    )


class RollingMedianResidualCpuForecastCandidate:
    """Forecast CPU and threshold the causal median of positive residuals."""

    def __init__(
        self,
        window_size: int = RESIDUAL_WINDOW_SIZE,
        target_false_positive_rate: float = TARGET_VALIDATION_FALSE_POSITIVE_RATE,
    ) -> None:
        if window_size < 1:
            raise ValueError("Residual window size must be at least one.")
        if not 0 < target_false_positive_rate < 1:
            raise ValueError("Target false-positive rate must be between 0 and 1.")
        self.window_size = window_size
        self.target_false_positive_rate = target_false_positive_rate
        self.forecaster = CpuForecastCandidate()
        self.threshold: float | None = None

    def fit(self, features: np.ndarray, cpu_targets: np.ndarray) -> None:
        self.forecaster.fit(features, cpu_targets)

    def residual_scores(
        self, features: np.ndarray, cpu_targets: np.ndarray
    ) -> np.ndarray:
        predictions = self.forecaster.model.predict(features)
        return np.maximum(0.0, cpu_targets - predictions)

    def calibrate(
        self, features: np.ndarray, cpu_targets: np.ndarray
    ) -> np.ndarray:
        residuals = self.residual_scores(features, cpu_targets)
        scores = rolling_positive_residual_medians(residuals, self.window_size)
        self.threshold = calibrated_upper_threshold(
            scores, self.target_false_positive_rate
        )
        return scores

    def score_with_history(
        self,
        features: Sequence[float],
        cpu_pct: float,
        residual_history: deque[float],
    ) -> float | None:
        residual = float(
            max(
                0.0,
                cpu_pct
                - self.forecaster.model.predict(
                    np.asarray([features], dtype=np.float64)
                )[0],
            )
        )
        residual_history.append(residual)
        if len(residual_history) < self.window_size:
            return None
        return float(np.median(residual_history))

    def is_anomaly(self, score: float | None) -> bool:
        if self.threshold is None:
            raise RuntimeError("Rolling median candidate has not been calibrated.")
        return bool(score is not None and score > self.threshold)
