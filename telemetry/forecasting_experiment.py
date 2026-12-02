"""Isolated synthetic CPU/RAM/TPS quantile-forecasting experiment."""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
from typing import Any, Sequence

import lightgbm
import numpy as np
from lightgbm import LGBMRegressor

from telemetry.generator import INDIA_TIMEZONE
from telemetry.phase11_18_scenario_evaluation import (
    DEFAULT_PROTOCOL as SCENARIO_PROTOCOL_PATH,
    generate_scenario_targets,
)
from telemetry.reference_dataset import ReferenceDatasetSettings, iter_samples

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL_PATH = ROOT / "docs" / "forecasting_experiment_protocol.md"
VALIDATION_PATH = ROOT / "reports" / "forecasting_experiment_validation_20261202.json"
CONFIG_PATH = ROOT / "reports" / "forecasting_experiment_config_20261202.json"
RESULTS_PATH = ROOT / "reports" / "forecasting_experiment_results_20261202.json"
MARKDOWN_PATH = ROOT / "reports" / "forecasting_experiment_results_20261202.md"
TEST_STARTED_PATH = ROOT / "reports" / ".forecasting_experiment_test_started"

START_DATE = date(2026, 6, 1)
DATASET_DAYS = 35
SAMPLE_INTERVAL_SECONDS = 1
PREDICTION_CADENCE_SECONDS = 15
HORIZON_SECONDS = 60
TRAIN_DAY_RANGE = (0, 14)
VALIDATION_DAY_RANGE = (15, 21)
TEST_DAY_RANGE = (22, 28)
CLEAN_DATA_SEED = 734291
SCENARIO_REFERENCE_SEED = 734292
SCENARIO_VALIDATION_SEED = 734293
SCENARIO_TEST_SEED = 734294
LIGHTGBM_SEED = 734295
BOOTSTRAP_SEED = 734296
QUANTILES = (0.05, 0.5, 0.95)
PHASES = ("opening", "midday", "closing", "weekday_off_session", "weekend")
PHASE_TO_CODE = {phase: index for index, phase in enumerate(PHASES)}
METRIC_ATTRIBUTES = {
    "cpu": "cpu_utilization_pct",
    "ram": "ram_utilization_pct",
    "tps": "transaction_throughput_tps",
}
FEATURE_NAMES = (
    "lag_mean_15",
    "lag_mean_30",
    "lag_mean_60",
    "lag_mean_300",
    "rolling_std_60",
    *(f"phase_{phase}" for phase in PHASES),
    "slot_of_day",
    "time_of_day_sin",
    "time_of_day_cos",
    "weekday",
    "same_slot_reference_median",
    "same_slot_reference_mad",
)

HYPERPARAMETER_GRID = tuple(
    {
        "num_leaves": leaves,
        "learning_rate": learning_rate,
        "n_estimators": estimators,
        "min_child_samples": 10,
    }
    for leaves in (7, 15)
    for learning_rate in (0.03, 0.07)
    for estimators in (100, 250)
)


class MetricExamples:
    def __init__(
        self,
        features: np.ndarray,
        targets: np.ndarray,
        last_values: np.ndarray,
        day_indices: np.ndarray,
        phase_codes: np.ndarray,
    ) -> None:
        self.features = features
        self.targets = targets
        self.last_values = last_values
        self.day_indices = day_indices
        self.phase_codes = phase_codes


def _validate_split_order(
    train_end: date,
    validation_start: date,
    validation_end: date,
    test_start: date,
    horizon_seconds: int = HORIZON_SECONDS,
) -> None:
    if not train_end < validation_start <= validation_end < test_start:
        raise ValueError("Splits must be strictly time ordered.")
    train_end_exclusive = datetime.combine(
        train_end + timedelta(days=1), time.min, tzinfo=INDIA_TIMEZONE
    )
    validation_start_time = datetime.combine(
        validation_start, time.min, tzinfo=INDIA_TIMEZONE
    )
    validation_end_exclusive = datetime.combine(
        validation_end + timedelta(days=1), time.min, tzinfo=INDIA_TIMEZONE
    )
    test_start_time = datetime.combine(
        test_start, time.min, tzinfo=INDIA_TIMEZONE
    )
    if (
        validation_start_time - train_end_exclusive
        < timedelta(seconds=horizon_seconds)
    ):
        raise ValueError("Train/validation purge gap is shorter than the horizon.")
    if (
        test_start_time - validation_end_exclusive
        < timedelta(seconds=horizon_seconds)
    ):
        raise ValueError("Validation/test purge gap is shorter than the horizon.")


def split_day_ranges() -> dict[str, tuple[int, int]]:
    _validate_split_order(
        START_DATE + timedelta(days=TRAIN_DAY_RANGE[1] - 1),
        START_DATE + timedelta(days=VALIDATION_DAY_RANGE[0]),
        START_DATE + timedelta(days=VALIDATION_DAY_RANGE[1] - 1),
        START_DATE + timedelta(days=TEST_DAY_RANGE[0]),
    )
    return {
        "train": TRAIN_DAY_RANGE,
        "validation": VALIDATION_DAY_RANGE,
        "test": TEST_DAY_RANGE,
    }


def causal_feature_vector(
    values: Sequence[float],
    index: int,
    timestamp: datetime,
    phase: str,
    reference_median: float,
    reference_mad: float,
) -> np.ndarray | None:
    """Build features at index using only values with indices strictly below it."""
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Prediction timestamps must be timezone-aware.")
    if index < 300 or index > len(values):
        return None
    local_timestamp = timestamp.astimezone(INDIA_TIMEZONE)
    time_of_day_seconds = (
        local_timestamp.hour * 3600
        + local_timestamp.minute * 60
        + local_timestamp.second
    )
    past = values[index - 300 : index]
    return _feature_vector_from_past(
        past,
        time_of_day_seconds,
        local_timestamp.weekday(),
        phase,
        reference_median,
        reference_mad,
    )


def _feature_vector_from_past(
    past_values: Sequence[float],
    time_of_day_seconds: int,
    weekday: int,
    phase: str,
    reference_median: float,
    reference_mad: float,
) -> np.ndarray:
    if len(past_values) < 300:
        raise ValueError("At least 300 seconds of past observations are required.")
    if phase not in PHASE_TO_CODE:
        raise ValueError(f"Unknown session phase: {phase}")
    past = np.asarray(past_values[-300:], dtype=np.float64)
    phase_features = [float(phase == candidate) for candidate in PHASES]
    angle = 2 * math.pi * time_of_day_seconds / 86400
    return np.asarray(
        [
            float(np.mean(past[-15:])),
            float(np.mean(past[-30:])),
            float(np.mean(past[-60:])),
            float(np.mean(past)),
            float(np.std(past[-60:])),
            *phase_features,
            float(time_of_day_seconds // 900),
            math.sin(angle),
            math.cos(angle),
            float(weekday),
            float(reference_median),
            float(reference_mad),
        ],
        dtype=np.float64,
    )


def quantile_crossing_count(predictions: np.ndarray) -> int:
    if predictions.ndim != 2 or predictions.shape[1] != len(QUANTILES):
        raise ValueError("Quantile predictions must have three columns.")
    return int(np.count_nonzero(np.diff(predictions, axis=1) < 0))


def _future_window_means(
    values: np.ndarray, prediction_indices: np.ndarray
) -> np.ndarray:
    prefix_sum = np.empty(len(values) + 1, dtype=np.float64)
    prefix_sum[0] = 0.0
    np.cumsum(values, dtype=np.float64, out=prefix_sum[1:])
    if np.any(prediction_indices + HORIZON_SECONDS >= len(values)):
        raise ValueError("A forecast target window extends beyond available history.")
    return (
        prefix_sum[prediction_indices + HORIZON_SECONDS + 1]
        - prefix_sum[prediction_indices + 1]
    ) / HORIZON_SECONDS


def _generate_clean_history() -> tuple[np.ndarray, np.ndarray]:
    settings = ReferenceDatasetSettings(
        seed=CLEAN_DATA_SEED,
        start_date_local=START_DATE,
        days=DATASET_DAYS,
        sample_interval_seconds=SAMPLE_INTERVAL_SECONDS,
        dataset_version="reference_v2",
    )
    sample_count = DATASET_DAYS * 86400
    values = np.empty((len(METRIC_ATTRIBUTES), sample_count), dtype=np.float64)
    phase_codes = np.empty(sample_count, dtype=np.uint8)
    metric_names = tuple(METRIC_ATTRIBUTES)
    for index, sample in enumerate(iter_samples(settings)):
        for metric_index, metric in enumerate(metric_names):
            values[metric_index, index] = float(
                getattr(sample, METRIC_ATTRIBUTES[metric])
            )
        phase = str(sample.workload_context["session_phase"])
        phase_codes[index] = PHASE_TO_CODE[phase]
    if index + 1 != sample_count:
        raise RuntimeError("Synthetic history generator returned an unexpected row count.")
    return values, phase_codes


def _metric_examples(values: np.ndarray, phase_codes: np.ndarray) -> MetricExamples:
    sample_count = len(values)
    prediction_indices = np.arange(
        0,
        sample_count - HORIZON_SECONDS,
        PREDICTION_CADENCE_SECONDS,
        dtype=np.int64,
    )
    day_indices_all = prediction_indices // 86400
    seconds_of_day = prediction_indices % 86400
    slot_indices = seconds_of_day // 900
    targets = _future_window_means(values, prediction_indices)

    reference_sums = np.zeros((DATASET_DAYS, 96), dtype=np.float64)
    reference_counts = np.zeros((DATASET_DAYS, 96), dtype=np.int16)
    reference_rows = (seconds_of_day % 900) + HORIZON_SECONDS < 900
    np.add.at(
        reference_sums,
        (day_indices_all[reference_rows], slot_indices[reference_rows]),
        targets[reference_rows],
    )
    np.add.at(
        reference_counts,
        (day_indices_all[reference_rows], slot_indices[reference_rows]),
        1,
    )
    daily_slot_means = np.divide(
        reference_sums,
        reference_counts,
        out=np.full_like(reference_sums, np.nan),
        where=reference_counts != 0,
    )
    reference_stats: dict[tuple[int, int], tuple[float, float]] = {}
    for day_index in range(1, TEST_DAY_RANGE[1]):
        for slot_index in range(96):
            prior_day_means = daily_slot_means[:day_index, slot_index]
            prior_day_means = prior_day_means[np.isfinite(prior_day_means)]
            if prior_day_means.size:
                median = float(np.median(prior_day_means))
                mad = float(np.median(np.abs(prior_day_means - median)))
                reference_stats[(day_index, slot_index)] = (median, mad)

    feature_rows: list[np.ndarray] = []
    target_rows: list[float] = []
    last_value_rows: list[float] = []
    row_days: list[int] = []
    row_phases: list[int] = []
    for row_index, sample_index in enumerate(prediction_indices):
        day_index = int(day_indices_all[row_index])
        if day_index >= TEST_DAY_RANGE[1] or sample_index < 300:
            continue
        slot_index = int(slot_indices[row_index])
        reference = reference_stats.get((day_index, slot_index))
        if reference is None:
            continue
        phase_code = int(phase_codes[sample_index])
        phase = PHASES[phase_code]
        time_of_day = int(seconds_of_day[row_index])
        weekday = (START_DATE.weekday() + day_index) % 7
        feature_rows.append(
            _feature_vector_from_past(
                values[sample_index - 300 : sample_index],
                time_of_day,
                weekday,
                phase,
                reference[0],
                reference[1],
            )
        )
        target_rows.append(float(targets[row_index]))
        last_value_rows.append(float(values[sample_index - 1]))
        row_days.append(day_index)
        row_phases.append(phase_code)
    return MetricExamples(
        np.asarray(feature_rows, dtype=np.float64),
        np.asarray(target_rows, dtype=np.float64),
        np.asarray(last_value_rows, dtype=np.float64),
        np.asarray(row_days, dtype=np.int16),
        np.asarray(row_phases, dtype=np.uint8),
    )


def _masks(examples: MetricExamples) -> dict[str, np.ndarray]:
    ranges = split_day_ranges()
    return {
        name: (examples.day_indices >= start) & (examples.day_indices < end)
        for name, (start, end) in ranges.items()
    }


def _fit_quantile_models(
    features: np.ndarray, targets: np.ndarray, config: dict[str, Any]
) -> dict[float, LGBMRegressor]:
    models: dict[float, LGBMRegressor] = {}
    for quantile in QUANTILES:
        model = LGBMRegressor(
            objective="quantile",
            alpha=quantile,
            num_leaves=int(config["num_leaves"]),
            learning_rate=float(config["learning_rate"]),
            n_estimators=int(config["n_estimators"]),
            min_child_samples=int(config["min_child_samples"]),
            random_state=LIGHTGBM_SEED,
            deterministic=True,
            force_col_wise=True,
            n_jobs=1,
            verbosity=-1,
            bagging_seed=LIGHTGBM_SEED,
            feature_fraction_seed=LIGHTGBM_SEED,
            data_random_seed=LIGHTGBM_SEED,
        )
        model.fit(features, targets)
        models[quantile] = model
    return models


def _predict_quantiles(
    models: dict[float, LGBMRegressor], features: np.ndarray
) -> np.ndarray:
    return np.column_stack([models[q].predict(features) for q in QUANTILES])


def _pinball_loss(targets: np.ndarray, predictions: np.ndarray, q: float) -> float:
    errors = targets - predictions
    return float(np.mean(np.maximum(q * errors, (q - 1) * errors)))


def _training_iqr(targets: np.ndarray) -> float:
    lower, upper = np.quantile(targets, (0.25, 0.75))
    return max(float(upper - lower), np.finfo(np.float64).eps)


def _tune(
    data: dict[str, MetricExamples],
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[float, LGBMRegressor]]]:
    masks = {metric: _masks(examples) for metric, examples in data.items()}
    candidates: list[dict[str, Any]] = []
    best_models: dict[str, dict[float, LGBMRegressor]] = {}
    for config in HYPERPARAMETER_GRID:
        metric_scores: dict[str, float] = {}
        candidate_models: dict[str, dict[float, LGBMRegressor]] = {}
        for metric, examples in data.items():
            train_mask = masks[metric]["train"]
            validation_mask = masks[metric]["validation"]
            x_train = examples.features[train_mask]
            y_train = examples.targets[train_mask]
            x_validation = examples.features[validation_mask]
            y_validation = examples.targets[validation_mask]
            models = _fit_quantile_models(x_train, y_train, config)
            predictions = _predict_quantiles(models, x_validation)
            mean_pinball = float(
                np.mean(
                    [
                        _pinball_loss(y_validation, predictions[:, index], q)
                        for index, q in enumerate(QUANTILES)
                    ]
                )
            )
            metric_scores[metric] = mean_pinball / _training_iqr(y_train)
            candidate_models[metric] = models
        score = float(np.mean(list(metric_scores.values())))
        candidates.append(
            {
                "config": dict(config),
                "normalized_validation_pinball": score,
                "normalized_validation_pinball_by_metric": metric_scores,
            }
        )
        if not best_models or score < min(
            item["normalized_validation_pinball"] for item in candidates[:-1]
        ):
            best_models = candidate_models

    selected = min(
        candidates,
        key=lambda item: (
            item["normalized_validation_pinball"],
            item["config"]["n_estimators"],
            item["config"]["num_leaves"],
            item["config"]["learning_rate"],
        ),
    )
    if selected["config"] != next(
        item["config"]
        for item in candidates
        if item["normalized_validation_pinball"]
        == min(
            candidate["normalized_validation_pinball"]
            for candidate in candidates
        )
    ):
        best_models = {
            metric: _fit_quantile_models(
                examples.features[_masks(examples)["train"]],
                examples.targets[_masks(examples)["train"]],
                selected["config"],
            )
            for metric, examples in data.items()
        }
    return selected, candidates, best_models


def _metric_summary(
    targets: np.ndarray,
    predictions: np.ndarray,
    interval_available: bool,
) -> dict[str, Any]:
    lower = predictions[:, 0]
    median = predictions[:, 1]
    upper = predictions[:, 2]
    ordered = lower <= upper
    return {
        "count": int(len(targets)),
        "mae": float(np.mean(np.abs(targets - median))),
        "rmse": float(np.sqrt(np.mean(np.square(targets - median)))),
        "pinball_loss": {
            f"{q:.2f}": _pinball_loss(targets, predictions[:, index], q)
            for index, q in enumerate(QUANTILES)
        },
        "interval_90": (
            {
                "coverage": float(
                    np.mean((targets >= lower) & (targets <= upper))
                ),
                "mean_width": (
                    float(np.mean(upper[ordered] - lower[ordered]))
                    if np.any(ordered)
                    else None
                ),
                "ordered_count": int(np.count_nonzero(ordered)),
                "crossing_count": int(np.count_nonzero(~ordered)),
            }
            if interval_available
            else None
        ),
    }


def _bootstrap_day_differences(
    targets: np.ndarray,
    lightgbm_prediction: np.ndarray,
    comparator_prediction: np.ndarray,
    day_indices: np.ndarray,
    seed_offset: int,
) -> dict[str, Any]:
    day_differences: list[float] = []
    for day in np.unique(day_indices):
        selected = day_indices == day
        lightgbm_mae = float(
            np.mean(np.abs(targets[selected] - lightgbm_prediction[selected]))
        )
        comparator_mae = float(
            np.mean(np.abs(targets[selected] - comparator_prediction[selected]))
        )
        day_differences.append(lightgbm_mae - comparator_mae)
    differences = np.asarray(day_differences, dtype=np.float64)
    rng = np.random.default_rng(BOOTSTRAP_SEED + seed_offset)
    samples = rng.choice(
        differences, size=(2000, len(differences)), replace=True
    ).mean(axis=1)
    lightgbm_mean = float(
        np.mean([np.mean(np.abs(targets[day_indices == day] - lightgbm_prediction[day_indices == day]))
                 for day in np.unique(day_indices)])
    )
    comparator_mean = float(
        np.mean([np.mean(np.abs(targets[day_indices == day] - comparator_prediction[day_indices == day]))
                 for day in np.unique(day_indices)])
    )
    return {
        "mean_daily_mae_difference_lightgbm_minus_comparator": float(
            np.mean(differences)
        ),
        "day_to_day_standard_deviation": (
            float(np.std(differences, ddof=1)) if len(differences) > 1 else 0.0
        ),
        "day_block_bootstrap_95pct_ci": [
            float(np.quantile(samples, 0.025)),
            float(np.quantile(samples, 0.975)),
        ],
        "mean_daily_mae_lightgbm": lightgbm_mean,
        "mean_daily_mae_comparator": comparator_mean,
        "relative_mae_improvement_percent": (
            100 * (comparator_mean - lightgbm_mean) / comparator_mean
            if comparator_mean
            else None
        ),
        "daily_differences": [float(value) for value in differences],
    }


def _evaluate(
    examples: MetricExamples,
    selected_mask: np.ndarray,
    quantile_predictions: np.ndarray,
) -> dict[str, Any]:
    targets = examples.targets[selected_mask]
    features = examples.features[selected_mask]
    last_values = examples.last_values[selected_mask]
    days = examples.day_indices[selected_mask]
    phases = examples.phase_codes[selected_mask]
    selected_predictions = quantile_predictions[selected_mask]
    baseline = np.column_stack(
        (features[:, 2], features[:, 2], features[:, 2])
    )
    naive = np.column_stack(
        (last_values, last_values, last_values)
    )
    models = {
        "lightgbm_quantile": selected_predictions,
        "rolling_statistics_baseline": baseline,
        "naive_last_value": naive,
    }
    result: dict[str, Any] = {
        "by_model": {},
        "by_phase": {},
        "daily_variation": {},
    }
    for model_name, predictions in models.items():
        interval_available = model_name == "lightgbm_quantile"
        result["by_model"][model_name] = _metric_summary(
            targets, predictions, interval_available
        )
        result["by_phase"][model_name] = {}
        for phase_code, phase in enumerate(PHASES):
            phase_mask = phases == phase_code
            if np.any(phase_mask):
                result["by_phase"][model_name][phase] = _metric_summary(
                    targets[phase_mask],
                    predictions[phase_mask],
                    interval_available,
                )

    for comparator_name, comparator in (
        ("rolling_statistics_baseline", baseline[:, 1]),
        ("naive_last_value", naive[:, 1]),
    ):
        result["daily_variation"][
            f"lightgbm_vs_{comparator_name}"
        ] = _bootstrap_day_differences(
            targets,
            selected_predictions[:, 1],
            comparator,
            days,
            seed_offset=len(result["daily_variation"]) * 100,
        )
    return result


def _format_split_ranges(data: dict[str, MetricExamples]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, (start, end) in split_day_ranges().items():
        start_date = START_DATE + timedelta(days=start)
        end_date = START_DATE + timedelta(days=end - 1)
        first = datetime.combine(start_date, time.min, tzinfo=INDIA_TIMEZONE)
        last = datetime.combine(
            end_date, time(23, 59, 59), tzinfo=INDIA_TIMEZONE
        )
        result[name] = {
            "start_local_inclusive": first.isoformat(),
            "end_local_inclusive": last.isoformat(),
            "rows_by_metric": {
                metric: int(np.count_nonzero(_masks(examples)[name]))
                for metric, examples in data.items()
            },
        }
    return result


def _protocol_digest() -> str:
    return hashlib.sha256(PROTOCOL_PATH.read_bytes()).hexdigest()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _validation_stage(
    data: dict[str, MetricExamples], environment: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    if CONFIG_PATH.exists() or VALIDATION_PATH.exists():
        raise FileExistsError(
            "Validation outputs already exist; refusing to overwrite the frozen experiment."
        )
    selected, candidates, selected_models = _tune(data)
    validation_results: dict[str, Any] = {}
    for metric, examples in data.items():
        masks = _masks(examples)
        validation_mask = masks["validation"]
        predictions = np.full(
            (len(examples.targets), len(QUANTILES)), np.nan, dtype=np.float64
        )
        predictions[validation_mask] = _predict_quantiles(
            selected_models[metric], examples.features[validation_mask]
        )
        validation_results[metric] = _evaluate(
            examples, validation_mask, predictions
        )
    validation_report = {
        "protocol": "docs/forecasting_experiment_protocol.md",
        "protocol_sha256": _protocol_digest(),
        "environment": environment,
        "data": {
            "generator": "telemetry.reference_dataset.iter_samples",
            "dataset_version": "reference_v2",
            "seed": CLEAN_DATA_SEED,
            "sample_interval_seconds": SAMPLE_INTERVAL_SECONDS,
            "prediction_cadence_seconds": PREDICTION_CADENCE_SECONDS,
            "generated_days": DATASET_DAYS,
            "generated_start_local": START_DATE.isoformat(),
            "generated_end_local_inclusive": (
                START_DATE + timedelta(days=DATASET_DAYS - 1)
            ).isoformat(),
        },
        "features": list(FEATURE_NAMES),
        "splits": _format_split_ranges(data),
        "validation_tuning": {
            "selection_score": "mean per-metric pinball / training-target IQR; equally averaged across metrics and quantiles",
            "selected": selected,
            "grid_results": candidates,
        },
        "validation_metrics": validation_results,
        "test_policy": "Untouched; test evaluation is performed once after the frozen config is saved.",
    }
    freeze = {
        "protocol_sha256": validation_report["protocol_sha256"],
        "selection_rule": validation_report["validation_tuning"][
            "selection_score"
        ],
        "selected_config": selected["config"],
        "selected_validation_score": selected["normalized_validation_pinball"],
        "lightgbm_seed": LIGHTGBM_SEED,
        "saved_before_test": True,
    }
    _write_json(VALIDATION_PATH, validation_report)
    _write_json(CONFIG_PATH, freeze)
    if not CONFIG_PATH.is_file():
        raise RuntimeError("Frozen configuration was not persisted before test.")
    return validation_report, freeze


def _scenario_protocol_with_fresh_seeds() -> dict[str, Any]:
    protocol = json.loads(SCENARIO_PROTOCOL_PATH.read_text(encoding="utf-8"))
    protocol = deepcopy(protocol)
    protocol["seeds"].update(
        {
            "references": SCENARIO_REFERENCE_SEED,
            "validation": SCENARIO_VALIDATION_SEED,
            "test": SCENARIO_TEST_SEED,
        }
    )
    return protocol


def _scenario_examples() -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    protocol = _scenario_protocol_with_fresh_seeds()
    targets, metadata = generate_scenario_targets(protocol, "test")
    rows: dict[str, list[dict[str, Any]]] = {
        metric: [] for metric in METRIC_ATTRIBUTES
    }
    for target in targets:
        bucket = target.bucket
        slot_hour, slot_minute = (
            int(part) for part in bucket.slot_start_local.split(":")
        )
        for metric in METRIC_ATTRIBUTES:
            values = np.asarray(bucket.values[metric], dtype=np.float64)
            labels = np.asarray(bucket.labels[metric], dtype=bool)
            references = target.references[metric]
            latest_reference = references[0]
            per_day_reference = [
                float(
                    np.mean(
                        [
                            np.mean(
                                reference[offset + 1 : offset + HORIZON_SECONDS + 1]
                            )
                            for offset in range(0, 900 - HORIZON_SECONDS, 15)
                            if (offset % 900) + HORIZON_SECONDS < 900
                        ]
                    )
                )
                for reference in references
            ]
            reference_median = float(np.median(per_day_reference))
            reference_mad = float(
                np.median(np.abs(np.asarray(per_day_reference) - reference_median))
            )
            phase = "midday" if bucket.session_phase == "active_trading" else bucket.session_phase
            weekday = bucket.trading_date.weekday()
            normal_case = not target.events
            for offset in range(0, 900 - HORIZON_SECONDS, PREDICTION_CADENCE_SECONDS):
                current_past = values[max(0, offset - 300) : offset]
                missing_history = 300 - len(current_past)
                reference_start = max(0, offset - missing_history)
                past = np.concatenate(
                    (
                        np.asarray(
                            latest_reference[
                                reference_start : reference_start + missing_history
                            ],
                            dtype=np.float64,
                        )
                        if missing_history
                        else np.asarray([], dtype=np.float64),
                        current_past,
                    )
                )
                feature = _feature_vector_from_past(
                    past,
                    offset
                    + slot_hour * 3600
                    + slot_minute * 60,
                    weekday,
                    phase,
                    reference_median,
                    reference_mad,
                )
                target_value = float(
                    np.mean(values[offset + 1 : offset + HORIZON_SECONDS + 1])
                )
                event_overlap = bool(
                    np.any(labels[offset + 1 : offset + HORIZON_SECONDS + 1])
                )
                rows[metric].append(
                    {
                        "features": feature,
                        "target": target_value,
                        "last_value": float(
                            values[offset - 1]
                            if offset
                            else latest_reference[-1]
                        ),
                        "event_overlap": event_overlap,
                        "normal_case": normal_case,
                        "case_id": target.case_id,
                        "scenario_type": target.scenario_type,
                        "phase": phase,
                    }
                )
    return rows, {
        "source_protocol_id": protocol["protocol_id"],
        "seeds": {
            "references": SCENARIO_REFERENCE_SEED,
            "validation": SCENARIO_VALIDATION_SEED,
            "test": SCENARIO_TEST_SEED,
        },
        "test_generation_metadata": metadata,
        "tuning_use": "none; test scenarios are informational only",
    }


def _scenario_interaction(
    scenarios: dict[str, list[dict[str, Any]]],
    models: dict[str, dict[float, LGBMRegressor]],
) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for metric, records in scenarios.items():
        features = np.asarray(
            [record["features"] for record in records], dtype=np.float64
        )
        targets = np.asarray([record["target"] for record in records])
        last_values = np.asarray([record["last_value"] for record in records])
        predictions = _predict_quantiles(models[metric], features)
        event_mask = np.asarray(
            [record["event_overlap"] for record in records], dtype=bool
        )
        normal_mask = np.asarray(
            [record["normal_case"] for record in records], dtype=bool
        )
        outside = (targets < predictions[:, 0]) | (targets > predictions[:, 2])
        event_case_ids = {
            record["case_id"]
            for record, has_event in zip(records, event_mask, strict=True)
            if has_event
        }
        event_cases_outside = {
            records[index]["case_id"]
            for index in np.flatnonzero(event_mask & outside)
        }
        normal_case_ids = {
            record["case_id"] for record in records if record["normal_case"]
        }
        normal_cases_outside = {
            records[index]["case_id"]
            for index in np.flatnonzero(normal_mask & outside)
        }
        summary[metric] = {
            "labelled_event_cases": len(event_case_ids),
            "event_cases_with_any_outside_target_window": len(event_cases_outside),
            "event_case_outside_rate": (
                len(event_cases_outside) / len(event_case_ids)
                if event_case_ids
                else None
            ),
            "injected_event_target_windows": int(np.count_nonzero(event_mask)),
            "injected_event_windows_outside_90_interval": int(
                np.count_nonzero(event_mask & outside)
            ),
            "injected_event_outside_rate": (
                float(np.mean(outside[event_mask])) if np.any(event_mask) else None
            ),
            "normal_case_count": len(normal_case_ids),
            "normal_cases_with_any_false_exit": len(normal_cases_outside),
            "normal_case_false_exit_fraction": (
                len(normal_cases_outside) / len(normal_case_ids)
                if normal_case_ids
                else None
            ),
            "normal_case_target_windows": int(np.count_nonzero(normal_mask)),
            "normal_case_false_exits_outside_90_interval": int(
                np.count_nonzero(normal_mask & outside)
            ),
            "normal_case_false_exit_rate": (
                float(np.mean(outside[normal_mask]))
                if np.any(normal_mask)
                else None
            ),
            "mean_absolute_residual_event_windows": (
                float(np.mean(np.abs(targets[event_mask] - predictions[event_mask, 1])))
                if np.any(event_mask)
                else None
            ),
            "mean_absolute_residual_normal_cases": (
                float(np.mean(np.abs(targets[normal_mask] - predictions[normal_mask, 1])))
                if np.any(normal_mask)
                else None
            ),
            "naive_last_value_mean_absolute_residual": float(
                np.mean(np.abs(targets - last_values))
            ),
            "quantile_crossings": quantile_crossing_count(predictions),
        }
    return summary


def _markdown_report(report: dict[str, Any]) -> str:
    test_results = report["test_metrics"]
    lines = [
        "# Experimental CPU/RAM/TPS Forecasting Results",
        "",
        "This is an isolated synthetic experiment, not a production evaluation.",
        "",
        "## Protocol and validation",
        "",
        f"- Protocol: [forecasting_experiment_protocol.md](../docs/forecasting_experiment_protocol.md)",
        f"- Clean synthetic generator: `{report['data']['generator']}`, seed `{report['data']['seed']}`; 1-second observations, 15-second predictions, 60-second horizon.",
        f"- LightGBM `{report['environment']['lightgbm']}`; selected validation config: `{json.dumps(report['selected_config'], sort_keys=True)}`.",
        f"- Time-ordered splits: train `{report['splits']['train']['start_local_inclusive'][:10]}`–`{report['splits']['train']['end_local_inclusive'][:10]}`, validation `{report['splits']['validation']['start_local_inclusive'][:10]}`–`{report['splits']['validation']['end_local_inclusive'][:10]}`, test `{report['splits']['test']['start_local_inclusive'][:10]}`–`{report['splits']['test']['end_local_inclusive'][:10]}`; full-day purge gaps.",
        "",
        "## One-time clean test",
        "",
        "| Metric | Model | MAE | RMSE | 90% coverage | Mean width |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for metric, metric_results in test_results.items():
        for model_name, scores in metric_results["by_model"].items():
            interval = scores["interval_90"]
            coverage = f"{interval['coverage']:.4f}" if interval else "n/a"
            width = f"{interval['mean_width']:.4f}" if interval else "n/a"
            lines.append(
                f"| {metric} | {model_name} | {scores['mae']:.4f} | {scores['rmse']:.4f} | {coverage} | {width} |"
            )
    lines.append(
        "Baseline and naive models are point forecasts; their interval coverage and width are not applicable."
    )
    lines.append(
        "LightGBM test quantile crossing counts: "
        + ", ".join(
            f"{metric} {test_results[metric]['by_model']['lightgbm_quantile']['interval_90']['crossing_count']}"
            for metric in METRIC_ATTRIBUTES
        )
        + "."
    )
    lines.extend(
        [
            "",
            "Day-block bootstrap intervals and per-phase metrics are in the JSON.",
            "",
            "## Anomaly interaction (information only)",
            "",
            "| Metric | Event cases outside/total | Normal cases with false exit/total | Event windows outside/total | Normal windows false exits/total |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for metric, item in report["anomaly_interaction"]["by_metric"].items():
        lines.append(
            f"| {metric} | {item['event_cases_with_any_outside_target_window']}/{item['labelled_event_cases']} ({item['event_case_outside_rate']:.3f}) | {item['normal_cases_with_any_false_exit']}/{item['normal_case_count']} ({item['normal_case_false_exit_fraction']:.3f}) | {item['injected_event_windows_outside_90_interval']}/{item['injected_event_target_windows']} ({item['injected_event_outside_rate']:.3f}) | {item['normal_case_false_exits_outside_90_interval']}/{item['normal_case_target_windows']} ({item['normal_case_false_exit_rate']:.3f}) |"
        )
    lines.extend(
        [
            "",
            "## Limitations",
            "",
            "- Synthetic data and scenarios only; the interval reflects synthetic noise, not calibrated production uncertainty.",
            "- Phase 11.18 scenarios use a separate synthetic generator and are used only for information-only interaction counts, never tuning.",
            "- Results are not production evidence and do not change detector or dashboard behavior.",
            "",
        ]
    )
    return "\n".join(lines)


def run_experiment() -> dict[str, Any]:
    if not PROTOCOL_PATH.is_file():
        raise FileNotFoundError("The pre-registered protocol is missing.")
    if any(
        path.exists()
        for path in (VALIDATION_PATH, CONFIG_PATH, RESULTS_PATH, TEST_STARTED_PATH)
    ):
        raise FileExistsError(
            "Experiment outputs or test-start marker already exist; refusing to rerun."
        )
    _validate_split_order(
        START_DATE + timedelta(days=TRAIN_DAY_RANGE[1] - 1),
        START_DATE + timedelta(days=VALIDATION_DAY_RANGE[0]),
        START_DATE + timedelta(days=VALIDATION_DAY_RANGE[1] - 1),
        START_DATE + timedelta(days=TEST_DAY_RANGE[0]),
    )
    values, phase_codes = _generate_clean_history()
    data = {
        metric: _metric_examples(values[index], phase_codes)
        for index, metric in enumerate(METRIC_ATTRIBUTES)
    }
    environment = {
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "lightgbm": lightgbm.__version__,
    }
    validation_report, freeze = _validation_stage(data, environment)

    scenario_rows, scenario_metadata = _scenario_examples()
    selected_config = freeze["selected_config"]
    fit_models: dict[str, dict[float, LGBMRegressor]] = {}
    train_masks = {
        metric: _masks(examples)["train"] for metric, examples in data.items()
    }
    for metric, examples in data.items():
        fit_models[metric] = _fit_quantile_models(
            examples.features[train_masks[metric]],
            examples.targets[train_masks[metric]],
            selected_config,
        )

    TEST_STARTED_PATH.write_text(
        "Primary clean-history test evaluation started once.\n", encoding="utf-8"
    )
    test_metrics: dict[str, Any] = {}
    for metric, examples in data.items():
        test_mask = _masks(examples)["test"]
        predictions = np.full(
            (len(examples.targets), len(QUANTILES)), np.nan, dtype=np.float64
        )
        predictions[test_mask] = _predict_quantiles(
            fit_models[metric], examples.features[test_mask]
        )
        test_metrics[metric] = _evaluate(examples, test_mask, predictions)
    anomaly_summary = _scenario_interaction(scenario_rows, fit_models)

    report = {
        "protocol": "docs/forecasting_experiment_protocol.md",
        "protocol_sha256": _protocol_digest(),
        "environment": environment,
        "data": validation_report["data"],
        "seeds": {
            "clean_data": CLEAN_DATA_SEED,
            "lightgbm": LIGHTGBM_SEED,
            "day_bootstrap": BOOTSTRAP_SEED,
        },
        "splits": validation_report["splits"],
        "selected_config": selected_config,
        "selected_validation_score": freeze["selected_validation_score"],
        "validation_tuning": validation_report["validation_tuning"],
        "validation_metrics": validation_report["validation_metrics"],
        "test_policy": {
            "primary_test_evaluations": 1,
            "trained_on": "train split only",
            "test_used_for_tuning": False,
        },
        "test_metrics": test_metrics,
        "anomaly_interaction": {
            "information_only": True,
            "source": "reports/phase11_18_scenario_protocol_20261201.json generator",
            "data": scenario_metadata,
            "by_metric": anomaly_summary,
        },
        "limitations": [
            "Synthetic data and scenarios only.",
            "Intervals reflect synthetic noise and are not calibrated production uncertainty.",
            "Results are not production evidence.",
            "No live detection, detector defaults/configuration, or dashboard integration.",
        ],
    }
    _write_json(RESULTS_PATH, report)
    MARKDOWN_PATH.write_text(_markdown_report(report), encoding="utf-8")
    TEST_STARTED_PATH.unlink()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    report = run_experiment()
    print(
        json.dumps(
            {
                "validation": str(VALIDATION_PATH.relative_to(ROOT)),
                "frozen_config": str(CONFIG_PATH.relative_to(ROOT)),
                "results_json": str(RESULTS_PATH.relative_to(ROOT)),
                "results_markdown": str(MARKDOWN_PATH.relative_to(ROOT)),
                "selected_config": report["selected_config"],
                "primary_test_evaluations": report["test_policy"][
                    "primary_test_evaluations"
                ],
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
