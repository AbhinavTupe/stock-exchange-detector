from datetime import datetime

import numpy as np
import pytest

from telemetry.forecasting_experiment import (
    QUANTILES,
    _future_window_means,
    _fit_quantile_models,
    _validate_split_order,
    causal_feature_vector,
    quantile_crossing_count,
)
from telemetry.generator import INDIA_TIMEZONE


def test_target_is_mean_of_observations_in_next_60_seconds() -> None:
    values = np.arange(100, dtype=np.float64)

    targets = _future_window_means(values, np.asarray([0, 15]))

    assert targets.tolist() == pytest.approx(
        [np.mean(values[1:61]), np.mean(values[16:76])]
    )


def test_features_do_not_change_when_current_or_future_values_change() -> None:
    values = np.arange(600, dtype=np.float64)
    altered = values.copy()
    altered[400:] += 10000
    prediction_index = 400
    timestamp = datetime(2026, 6, 1, 10, 0, tzinfo=INDIA_TIMEZONE)

    original_features = causal_feature_vector(
        values, prediction_index, timestamp, "midday", 50.0, 3.0
    )
    altered_features = causal_feature_vector(
        altered, prediction_index, timestamp, "midday", 50.0, 3.0
    )

    assert original_features is not None
    np.testing.assert_array_equal(original_features, altered_features)


def test_split_order_requires_full_horizon_purge_gaps() -> None:
    _validate_split_order(
        datetime(2026, 6, 14).date(),
        datetime(2026, 6, 16).date(),
        datetime(2026, 6, 21).date(),
        datetime(2026, 6, 23).date(),
    )

    with pytest.raises(ValueError, match="purge gap"):
        _validate_split_order(
            datetime(2026, 6, 14).date(),
            datetime(2026, 6, 15).date(),
            datetime(2026, 6, 21).date(),
            datetime(2026, 6, 23).date(),
        )


def test_quantile_crossing_count_reports_unordered_intervals() -> None:
    predictions = np.asarray(
        [
            [1.0, 2.0, 3.0],
            [4.0, 3.0, 2.0],
            [0.0, 1.0, 2.0],
            [3.0, 2.0, 4.0],
        ]
    )

    assert quantile_crossing_count(predictions) == 3
    with pytest.raises(ValueError, match="three columns"):
        quantile_crossing_count(predictions[:, :2])


def test_lightgbm_quantile_models_are_deterministic_for_pinned_seed() -> None:
    features = np.arange(120, dtype=np.float64).reshape(30, 4) / 10
    targets = np.sin(np.arange(30, dtype=np.float64)) + np.arange(30) / 10
    config = {
        "num_leaves": 7,
        "learning_rate": 0.07,
        "n_estimators": 12,
        "min_child_samples": 10,
    }

    first = _fit_quantile_models(features, targets, config)
    second = _fit_quantile_models(features, targets, config)
    first_predictions = np.column_stack(
        [first[q].predict(features) for q in QUANTILES]
    )
    second_predictions = np.column_stack(
        [second[q].predict(features) for q in QUANTILES]
    )

    np.testing.assert_array_equal(first_predictions, second_predictions)
