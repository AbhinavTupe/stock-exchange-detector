from collections import deque
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from telemetry.anomaly_candidates import TelemetryRecord, feature_vector
from telemetry.cpu_forecast_phase43 import (
    RollingMedianResidualCpuForecastCandidate,
    rolling_positive_residual_medians,
)


def test_rolling_residual_medians_use_only_current_and_past_values() -> None:
    residuals = [0.0, 0.0, 0.0, 0.0, 10.0, 100.0]

    scores = rolling_positive_residual_medians(residuals, window_size=5)

    assert scores.tolist() == [0.0, 0.0]
    assert rolling_positive_residual_medians([3.0, -4.0, 7.0], 3).tolist() == [
        3.0
    ]
    assert rolling_positive_residual_medians([1.0, 2.0], 3).size == 0
    assert rolling_positive_residual_medians(residuals[:5], 5).tolist() == [0.0]


def test_rolling_median_candidate_validates_inputs_and_calibration() -> None:
    with pytest.raises(ValueError, match="window size"):
        RollingMedianResidualCpuForecastCandidate(window_size=0)
    with pytest.raises(ValueError, match="false-positive rate"):
        RollingMedianResidualCpuForecastCandidate(target_false_positive_rate=1.0)

    features = np.arange(60, dtype=np.float64).reshape(20, 3)
    targets = np.linspace(20, 60, 20, dtype=np.float64)
    candidate = RollingMedianResidualCpuForecastCandidate(window_size=3)

    with pytest.raises(RuntimeError, match="calibrated"):
        candidate.is_anomaly(None)

    candidate.fit(features[:12], targets[:12])
    validation_scores = candidate.calibrate(features[12:], targets[12:])

    assert len(validation_scores) == 6
    assert candidate.threshold == sorted(validation_scores)[
        int(np.ceil(0.99 * len(validation_scores))) - 1
    ]


def test_streaming_candidate_uses_causal_residual_history_only() -> None:
    features = np.arange(30, dtype=np.float64).reshape(10, 3)
    targets = np.linspace(20, 50, 10, dtype=np.float64)
    candidate = RollingMedianResidualCpuForecastCandidate(window_size=3)
    candidate.fit(features[:7], targets[:7])
    candidate.calibrate(features[7:], targets[7:])
    history = deque([0.0, 0.0], maxlen=3)
    predicted_cpu = float(candidate.forecaster.model.predict(features[7:8])[0])

    score = candidate.score_with_history(
        features[7], predicted_cpu + 6.0, history
    )

    assert score == pytest.approx(0.0)
    assert list(history) == pytest.approx([0.0, 0.0, 6.0])


def test_forecast_features_do_not_read_current_or_future_cpu_values() -> None:
    start = datetime(2026, 8, 17, tzinfo=timezone.utc)
    records = [
        TelemetryRecord(
            timestamp=start + timedelta(minutes=index),
            cpu_pct=40.0,
            ram_pct=50.0,
            throughput_tps=100,
            session_phase="weekday_off_session",
            workload_profile="weekday_off_session",
        )
        for index in range(20)
    ]
    cpu_values = [40.0 + index / 10 for index in range(len(records))]
    changed = list(cpu_values)
    changed[15:] = [99.0] * (len(changed) - 15)

    original_features = feature_vector(
        records, cpu_values, 15, candidate="forecast"
    )
    changed_features = feature_vector(records, changed, 15, candidate="forecast")

    assert original_features == changed_features
