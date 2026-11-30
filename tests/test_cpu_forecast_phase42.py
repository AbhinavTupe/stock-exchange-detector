from collections import deque

import numpy as np
import pytest

from telemetry.cpu_forecast_phase42 import (
    RESIDUAL_WINDOW_SIZE,
    RollingResidualCpuForecastCandidate,
    rolling_positive_residual_means,
)


def test_rolling_residual_scores_use_only_current_and_past_values() -> None:
    residuals = [0.0, 0.0, 0.0, 0.0, 10.0, 100.0]

    scores = rolling_positive_residual_means(residuals, window_size=5)

    assert scores.tolist() == [2.0, 22.0]
    assert len(scores) == len(residuals) - RESIDUAL_WINDOW_SIZE + 1
    assert rolling_positive_residual_means([3.0, -4.0, 7.0], 3).tolist() == [
        pytest.approx(10 / 3)
    ]


def test_candidate_calibrates_validation_scores_and_requires_calibration() -> None:
    features = np.arange(60, dtype=np.float64).reshape(20, 3)
    targets = np.linspace(20, 60, 20, dtype=np.float64)
    candidate = RollingResidualCpuForecastCandidate(window_size=3)

    with pytest.raises(RuntimeError, match="calibrated"):
        candidate.is_anomaly(1.0)

    candidate.fit(features[:12], targets[:12])
    validation_scores = candidate.calibrate(features[12:], targets[12:])

    assert len(validation_scores) == 6
    assert candidate.threshold == sorted(validation_scores)[
        int(np.ceil(0.99 * len(validation_scores))) - 1
    ]


def test_streaming_candidate_uses_causal_residual_history_only() -> None:
    features = np.arange(30, dtype=np.float64).reshape(10, 3)
    targets = np.linspace(20, 50, 10, dtype=np.float64)
    candidate = RollingResidualCpuForecastCandidate(window_size=3)
    candidate.fit(features[:7], targets[:7])
    candidate.calibrate(features[7:], targets[7:])
    history = deque([0.0, 0.0], maxlen=3)

    before_future_observation = candidate.score_with_history(
        features[7], float(candidate.forecaster.model.predict(features[7:8])[0] + 6),
        history,
    )

    assert before_future_observation == pytest.approx(2.0)
    assert list(history) == pytest.approx([0.0, 0.0, 6.0])
