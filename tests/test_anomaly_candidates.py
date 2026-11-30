from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from telemetry.anomaly_candidates import (
    AdaptiveStatisticalCandidate,
    CpuForecastCandidate,
    IsolationForestCandidate,
    TelemetryRecord,
    calibrated_upper_threshold,
    feature_matrices,
    feature_vector,
)


def _records(count: int = 40) -> list[TelemetryRecord]:
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    return [
        TelemetryRecord(
            timestamp=start + timedelta(minutes=index),
            cpu_pct=40 + index % 7,
            ram_pct=55 + index % 4,
            throughput_tps=1000 + index * 2,
            session_phase="midday",
            workload_profile="weekday_market_session",
        )
        for index in range(count)
    ]


def test_feature_matrices_use_past_lags_and_keep_forecast_target_separate() -> None:
    records = _records()
    forecast, isolation, targets = feature_matrices(records)
    changed_cpu = [record.cpu_pct for record in records]
    changed_cpu[25] += 20
    changed_forecast = feature_vector(
        records, changed_cpu, 25, candidate="forecast"
    )
    changed_isolation = feature_vector(
        records, changed_cpu, 25, candidate="isolation_forest"
    )

    assert forecast.shape[0] == len(records) - 15
    assert isolation.shape[0] == len(records) - 15
    assert targets[10] == records[25].cpu_pct
    assert np.array_equal(forecast[10], changed_forecast)
    assert not np.array_equal(isolation[10], changed_isolation)


def test_feature_builder_requires_a_history_and_valid_candidate() -> None:
    records = _records()
    cpus = [record.cpu_pct for record in records]

    with pytest.raises(ValueError, match="15 prior samples"):
        feature_vector(records, cpus, 14, candidate="forecast")
    with pytest.raises(ValueError, match="Unknown candidate"):
        feature_vector(records, cpus, 15, candidate="manual_session_rules")


def test_calibrated_upper_threshold_uses_normal_validation_scores() -> None:
    assert calibrated_upper_threshold(list(range(100))) == 98
    with pytest.raises(ValueError, match="[Aa]t least one"):
        calibrated_upper_threshold([])
    with pytest.raises(ValueError, match="between 0 and 1"):
        calibrated_upper_threshold([1, 2], 1)


def test_candidate_models_fit_and_calibrate_without_holdout_inputs() -> None:
    records = _records(120)
    forecast_features, isolation_features, targets = feature_matrices(records)
    train_end = 70
    validation_end = 90
    forecast = CpuForecastCandidate()
    forecast.fit(forecast_features[:train_end], targets[:train_end])
    forecast_threshold = forecast.calibrate(
        forecast_features[train_end:validation_end],
        targets[train_end:validation_end],
    )

    isolation = IsolationForestCandidate()
    isolation.fit(isolation_features[:train_end])
    isolation_threshold = isolation.calibrate(
        isolation_features[train_end:validation_end]
    )

    assert forecast_threshold >= 0
    assert isolation_threshold > 0
    assert isinstance(
        forecast.is_anomaly(
            forecast_features[validation_end], targets[validation_end]
        ),
        bool,
    )
    assert isinstance(isolation.is_anomaly(isolation_features[validation_end]), bool)


def test_adaptive_candidate_rejects_flagged_and_injected_updates() -> None:
    candidate = AdaptiveStatisticalCandidate([10.0] * 40, threshold=2.0)
    before = candidate.baseline_summary()

    assert not candidate.update(80.0, flagged=True)
    assert not candidate.update(11.0, flagged=False, injected=True)
    assert candidate.baseline_summary() == before
    assert candidate.rejected_flagged_updates == 1
    assert candidate.rejected_injected_updates == 1

    assert candidate.update(10.5, flagged=False)
    assert candidate.accepted_updates == 1
