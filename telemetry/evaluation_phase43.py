"""Compare Phase 2.4 and CPU forecast candidates on versioned synthetic data."""

import argparse
import csv
from collections import Counter, defaultdict, deque
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import statistics
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from telemetry.anomaly_candidates import (
    TARGET_VALIDATION_FALSE_POSITIVE_RATE,
    CpuForecastCandidate,
    TelemetryRecord,
    calibrated_upper_threshold,
    feature_matrices,
    feature_vector,
)
from telemetry.config import parse_market_sessions
from telemetry.cpu_forecast_phase42 import (
    RESIDUAL_WINDOW_SIZE,
    RollingResidualCpuForecastCandidate,
    rolling_positive_residual_means,
)
from telemetry.cpu_forecast_phase43 import (
    RollingMedianResidualCpuForecastCandidate,
    rolling_positive_residual_medians,
)
from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.evaluation_phase41 import (
    DEFAULT_CUTOFF_UTC,
    MINIMUM_HISTORY,
    SESSION_CATEGORIES,
    _development_normal_mask,
    chronological_split,
)
from telemetry.evaluation_phase42 import (
    NORMAL_WINDOW_SAMPLES,
    POST_TRANSITION_SAMPLES,
    _clone_phase24_detector,
    _incident_starts,
    _normal_scoring_indices,
    _session_counts,
    _session_for,
    _telemetry_sample,
)
from telemetry.generator import TelemetrySample

REPORT_VERSION = "phase4_3_cpu_forecast_v2"
DEFAULT_REPORT_PATH = Path("data/evaluations") / f"{REPORT_VERSION}.json"
DEFAULT_DATASETS = (
    Path("data/reference_v2/samples.csv"),
    Path("data/reference_v3/samples.csv"),
    Path("data/reference_v4/samples.csv"),
    Path("data/reference_v5/samples.csv"),
)
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
DETECTOR_PHASE24 = "phase2_4_control"
DETECTOR_PHASE41 = "cpu_forecast_phase4_1"
DETECTOR_PHASE42 = "cpu_forecast_phase4_2_rolling_residual"
DETECTOR_PHASE43 = "cpu_forecast_phase4_3_rolling_median_residual"
DETECTOR_NAMES = (
    DETECTOR_PHASE24,
    DETECTOR_PHASE41,
    DETECTOR_PHASE42,
    DETECTOR_PHASE43,
)
INCIDENT_MAGNITUDES = (5.0, 15.0, 30.0)
INCIDENT_DURATIONS = (1, 20)
SESSION_WINDOWS = parse_market_sessions("09:15-15:30")


def load_records(
    dataset_path: Path,
    cutoff_utc: datetime = DEFAULT_CUTOFF_UTC,
) -> tuple[list[TelemetryRecord], dict[str, Any]]:
    if cutoff_utc.tzinfo is None or cutoff_utc.utcoffset() is None:
        raise ValueError("Dataset cutoff must be timezone-aware.")
    manifest_path = dataset_path.parent / "manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    csv_bytes = dataset_path.read_bytes()
    digest = hashlib.sha256(csv_bytes).hexdigest()
    if digest != manifest.get("csv_sha256"):
        raise ValueError("Dataset CSV hash does not match its manifest.")

    records: list[TelemetryRecord] = []
    labels: set[str] = set()
    excluded_future_rows = 0
    with dataset_path.open("r", encoding="utf-8", newline="") as dataset_file:
        reader = csv.DictReader(dataset_file)
        expected_fields = {
            "timestamp_utc",
            "source_label",
            "cpu_utilization_pct",
            "ram_utilization_pct",
            "transaction_throughput_tps",
            "workload_context_json",
        }
        if not expected_fields.issubset(reader.fieldnames or ()):
            raise ValueError("Dataset CSV is missing telemetry columns.")
        for row in reader:
            timestamp = datetime.fromisoformat(row["timestamp_utc"])
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("Dataset timestamps must be timezone-aware.")
            if timestamp > cutoff_utc.astimezone(timestamp.tzinfo):
                excluded_future_rows += 1
                continue
            context = json.loads(row["workload_context_json"])
            if context.get("anomaly_injected") is True:
                raise ValueError("Dataset contains injection markers.")
            label = row["source_label"]
            if label != "NSE_SIM":
                raise ValueError("Every sample must be labelled NSE_SIM.")
            cpu = float(row["cpu_utilization_pct"])
            ram = float(row["ram_utilization_pct"])
            throughput = int(row["transaction_throughput_tps"])
            if not 0 <= cpu <= 100 or not 0 <= ram <= 100 or throughput < 0:
                raise ValueError("Dataset contains invalid telemetry metrics.")
            records.append(
                TelemetryRecord(
                    timestamp=timestamp,
                    cpu_pct=cpu,
                    ram_pct=ram,
                    throughput_tps=throughput,
                    session_phase=str(context["session_phase"]),
                    workload_profile=str(context["workload_profile"]),
                )
            )
            labels.add(label)
    if labels != {"NSE_SIM"} or not records:
        raise ValueError("Dataset must contain synthetic NSE_SIM records.")
    if any(left.timestamp >= right.timestamp for left, right in zip(records, records[1:])):
        raise ValueError("Dataset timestamps must be strictly chronological.")
    if any(
        (right.timestamp - left.timestamp).total_seconds() != 60
        for left, right in zip(records, records[1:])
    ):
        raise ValueError("Dataset must have contiguous one-minute samples.")

    metadata = {
        "dataset_version": manifest.get("dataset_version"),
        "path": str(dataset_path.resolve()),
        "manifest_path": str(manifest_path.resolve()),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "csv_sha256": digest,
        "generation_settings": manifest["generation_settings"],
        "cutoff_inclusive_utc": cutoff_utc.isoformat(),
        "excluded_future_rows": excluded_future_rows,
        "included_samples": len(records),
        "source_labels": sorted(labels),
        "injected_rows": 0,
        "synthetic_only": True,
        "start_timestamp_utc": records[0].timestamp.isoformat(),
        "end_timestamp_utc": records[-1].timestamp.isoformat(),
    }
    return records, metadata


def _causal_training_values(
    records: list[TelemetryRecord], train_end_index: int
) -> tuple[list[float], np.ndarray, dict[str, Any]]:
    training_cpu = [record.cpu_pct for record in records[:train_end_index]]
    accepted_mask, screen = _development_normal_mask(training_cpu)
    model_cpu = [record.cpu_pct for record in records]
    accepted_history: list[float] = []
    replacements = 0
    for index, cpu in enumerate(training_cpu):
        if accepted_mask[index]:
            accepted_history.append(cpu)
        else:
            if accepted_history:
                model_cpu[index] = statistics.median(accepted_history)
            replacements += 1
    post_training_replacements = 0
    training_center = float(screen["median_cpu_pct"])
    training_cutoff = float(screen["cutoff_deviation_pct"])
    for index in range(train_end_index, len(records)):
        cpu = records[index].cpu_pct
        if abs(cpu - training_center) <= training_cutoff:
            accepted_history.append(cpu)
        else:
            model_cpu[index] = statistics.median(accepted_history)
            post_training_replacements += 1
    screen.update(
        {
            "causal_replacements": replacements,
            "replaced_suspected_values_in_lag_history": replacements,
            "post_training_suspected_inputs_replaced": post_training_replacements,
            "replacement_rule": (
                "Each suspected value is replaced in the feature-history CPU "
                "sequence by the median of previously accepted values; no future "
                "sample is used and the forecaster is not adaptively updated."
            ),
        }
    )
    if not accepted_history:
        raise ValueError("No clean causal training CPU history remains.")
    return model_cpu, accepted_mask, screen


def _fit_and_calibrate(
    records: list[TelemetryRecord], split: dict[str, Any]
) -> tuple[
    CpuForecastCandidate,
    RollingResidualCpuForecastCandidate,
    RollingMedianResidualCpuForecastCandidate,
    dict[str, Any],
    list[float],
    np.ndarray,
    np.ndarray,
    dict[str, Any],
]:
    train_end = split["train_end_index"]
    validation_end = split["validation_end_index"]
    model_cpu, training_mask, training_screen = _causal_training_values(
        records, train_end
    )
    forecast_features, _, targets = feature_matrices(records, model_cpu)
    train_feature_end = train_end - MINIMUM_HISTORY
    validation_feature_end = validation_end - MINIMUM_HISTORY
    if train_feature_end <= 0 or validation_feature_end <= train_feature_end:
        raise ValueError("Chronological split leaves insufficient feature rows.")
    train_feature_mask = training_mask[MINIMUM_HISTORY:train_end]
    x_train = forecast_features[:train_feature_end][train_feature_mask]
    y_train = targets[:train_feature_end][train_feature_mask]

    phase41 = CpuForecastCandidate()
    phase41.fit(x_train, y_train)
    phase42 = RollingResidualCpuForecastCandidate()
    phase42.fit(x_train, y_train)
    phase43 = RollingMedianResidualCpuForecastCandidate()
    phase43.fit(x_train, y_train)

    all_predictions = phase41.model.predict(forecast_features)
    phase41_residuals = np.maximum(0.0, targets - all_predictions)
    phase42_residuals = phase42.residual_scores(forecast_features, targets)
    phase43_residuals = phase43.residual_scores(forecast_features, targets)
    if not (
        np.array_equal(phase41_residuals, phase42_residuals)
        and np.array_equal(phase41_residuals, phase43_residuals)
    ):
        raise AssertionError("Forecast candidate implementations diverged.")

    validation_rows = records[train_end:validation_end]
    training_center = float(training_screen["median_cpu_pct"])
    training_cutoff = float(training_screen["cutoff_deviation_pct"])
    validation_clean = np.asarray(
        [
            abs(record.cpu_pct - training_center) <= training_cutoff
            for record in validation_rows
        ],
        dtype=bool,
    )
    training_screen["suspected_validation_targets_excluded"] = int(
        len(validation_clean) - np.count_nonzero(validation_clean)
    )
    training_screen["suspected_holdout_feature_inputs_replaced"] = int(
        sum(
            abs(record.cpu_pct - training_center) > training_cutoff
            for record in records[validation_end:]
        )
    )
    validation_start_feature = train_end - MINIMUM_HISTORY
    validation_end_feature = validation_end - MINIMUM_HISTORY
    validation_residuals = phase41_residuals[
        validation_start_feature:validation_end_feature
    ]
    phase41_scores = validation_residuals
    rolling_means = rolling_positive_residual_means(
        validation_residuals, RESIDUAL_WINDOW_SIZE
    )
    rolling_medians = rolling_positive_residual_medians(
        validation_residuals, RESIDUAL_WINDOW_SIZE
    )
    if len(rolling_means) != len(validation_clean) - RESIDUAL_WINDOW_SIZE + 1:
        raise AssertionError("Validation rolling score alignment is invalid.")
    rolling_clean = np.asarray(
        [
            all(validation_clean[index : index + RESIDUAL_WINDOW_SIZE])
            for index in range(len(rolling_means))
        ],
        dtype=bool,
    )
    if not np.any(validation_clean) or not np.any(rolling_clean):
        raise ValueError("Suspected-sample screening left too little calibration data.")

    thresholds = {
        DETECTOR_PHASE41: calibrated_upper_threshold(
            phase41_scores[validation_clean]
        ),
        DETECTOR_PHASE42: calibrated_upper_threshold(rolling_means[rolling_clean]),
        DETECTOR_PHASE43: calibrated_upper_threshold(
            rolling_medians[rolling_clean]
        ),
    }
    phase41.threshold = thresholds[DETECTOR_PHASE41]
    phase42.threshold = thresholds[DETECTOR_PHASE42]
    phase43.threshold = thresholds[DETECTOR_PHASE43]
    for model in (phase41.model, phase42.forecaster.model, phase43.forecaster.model):
        model_predictions = model.predict(forecast_features)
        if not np.array_equal(all_predictions, model_predictions):
            raise AssertionError("Candidate models must use identical forecasts.")

    calibration: dict[str, Any] = {}
    score_sets = {
        DETECTOR_PHASE41: (phase41_scores, validation_clean),
        DETECTOR_PHASE42: (rolling_means, rolling_clean),
        DETECTOR_PHASE43: (rolling_medians, rolling_clean),
    }
    for detector, (scores, clean_mask) in score_sets.items():
        threshold = thresholds[detector]
        false_positives = int(np.count_nonzero(scores[clean_mask] > threshold))
        calibration[detector] = {
            "threshold_cpu_points": threshold,
            "method": (
                "Validation-only empirical upper quantile of positive CPU residual"
                if detector == DETECTOR_PHASE41
                else (
                    f"Validation-only empirical upper quantile of the mean of "
                    f"{RESIDUAL_WINDOW_SIZE} consecutive causal positive CPU residuals"
                    if detector == DETECTOR_PHASE42
                    else (
                        f"Validation-only empirical upper quantile of the median of "
                        f"{RESIDUAL_WINDOW_SIZE} consecutive causal positive CPU residuals"
                    )
                )
            ),
            "target_quantile_false_positive_rate": (
                TARGET_VALIDATION_FALSE_POSITIVE_RATE
            ),
            "clean_validation_scores": int(np.count_nonzero(clean_mask)),
            "validation_false_positives": false_positives,
            "validation_false_positive_rate": (
                false_positives / int(np.count_nonzero(clean_mask))
            ),
            "suspected_validation_rows_excluded": int(
                len(validation_clean) - np.count_nonzero(validation_clean)
            ),
            "suspected_validation_windows_excluded": (
                int(len(rolling_clean) - np.count_nonzero(rolling_clean))
                if detector != DETECTOR_PHASE41
                else 0
            ),
        }

    residual_by_index = np.zeros(len(records), dtype=np.float64)
    residual_by_index[MINIMUM_HISTORY:] = phase41_residuals
    return (
        phase41,
        phase42,
        phase43,
        calibration,
        model_cpu,
        forecast_features,
        residual_by_index,
        {
            **training_screen,
            "training_samples_used": int(np.count_nonzero(train_feature_mask)),
            "suspected_training_targets_excluded": int(
                len(training_mask) - np.count_nonzero(training_mask)
            ),
        },
    )


def _seed_validation_history(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    residual_by_index: np.ndarray,
    training_screen: dict[str, Any],
) -> list[float]:
    validation_start = split["train_end_index"]
    validation_end = split["validation_end_index"]
    center = float(training_screen["median_cpu_pct"])
    cutoff = float(training_screen["cutoff_deviation_pct"])
    history: list[float] = []
    for index in range(validation_end - 1, validation_start - 1, -1):
        if abs(records[index].cpu_pct - center) > cutoff:
            break
        history.append(float(residual_by_index[index]))
        if len(history) == RESIDUAL_WINDOW_SIZE - 1:
            break
    return list(reversed(history))


def _forecast_holdout_flags(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    phase41: CpuForecastCandidate,
    phase42: RollingResidualCpuForecastCandidate,
    phase43: RollingMedianResidualCpuForecastCandidate,
    forecast_features: np.ndarray,
    residual_by_index: np.ndarray,
    training_screen: dict[str, Any],
) -> dict[str, dict[int, bool]]:
    start = split["validation_end_index"]
    scores = {
        DETECTOR_PHASE41: {},
        DETECTOR_PHASE42: {},
        DETECTOR_PHASE43: {},
    }
    mean_history: deque[float] = deque(
        _seed_validation_history(records, split, residual_by_index, training_screen),
        maxlen=RESIDUAL_WINDOW_SIZE,
    )
    median_history: deque[float] = deque(mean_history, maxlen=RESIDUAL_WINDOW_SIZE)
    for index in range(start, len(records)):
        row = forecast_features[index - MINIMUM_HISTORY]
        cpu = records[index].cpu_pct
        scores[DETECTOR_PHASE41][index] = phase41.is_anomaly(row, cpu)
        mean_history.append(float(residual_by_index[index]))
        median_history.append(float(residual_by_index[index]))
        mean_score = (
            float(np.mean(mean_history))
            if len(mean_history) == RESIDUAL_WINDOW_SIZE
            else None
        )
        median_score = (
            float(np.median(median_history))
            if len(median_history) == RESIDUAL_WINDOW_SIZE
            else None
        )
        scores[DETECTOR_PHASE42][index] = phase42.is_anomaly(mean_score)
        scores[DETECTOR_PHASE43][index] = phase43.is_anomaly(median_score)
    return scores


def _phase24_full_holdout(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    incident_starts: set[int],
) -> tuple[dict[int, bool], dict[int, CpuAnomalyDetector], dict[str, Any]]:
    holdout_start = split["validation_end_index"]
    detector = CpuAnomalyDetector(
        build_reference_baselines(
            SESSION_WINDOWS, end_time=records[holdout_start].timestamp
        )
    )
    flags: dict[int, bool] = {}
    checkpoints: dict[int, CpuAnomalyDetector] = {}
    accepted_updates = 0
    rejected_flagged = 0
    for index in range(holdout_start, len(records)):
        record = records[index]
        if index in incident_starts:
            checkpoints[index] = _clone_phase24_detector(detector)
        sample = _telemetry_sample(record)
        result = detector.evaluate(sample)
        flags[index] = result.is_anomaly
        if result.is_anomaly:
            rejected_flagged += 1
        else:
            detector.update_baseline(sample, result)
            accepted_updates += 1
    return (
        flags,
        checkpoints,
        {
            "accepted_normal_holdout_updates": accepted_updates,
            "rejected_flagged_normal_holdout_updates": rejected_flagged,
            "reference_baseline_seed": 20261030,
            "reference_baseline_end_utc": records[holdout_start].timestamp.isoformat(),
        },
    )


def _all_normal_metrics(
    records: list[TelemetryRecord],
    start: int,
    end: int,
    flags_by_detector: dict[str, dict[int, bool]],
) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for detector, flags in flags_by_detector.items():
        periods: dict[str, Counter[str]] = {
            session: Counter() for session in SESSION_CATEGORIES
        }
        for index in range(start, end):
            session = _session_for(records[index])
            periods[session]["samples"] += 1
            periods[session]["false_positives"] += int(flags[index])
        report[detector] = {
            session: {
                "samples": periods[session]["samples"],
                "false_positives": periods[session]["false_positives"],
                "false_positive_rate": (
                    periods[session]["false_positives"] / periods[session]["samples"]
                    if periods[session]["samples"]
                    else None
                ),
            }
            for session in SESSION_CATEGORIES
        }
    return report


def _selected_normal_metrics(
    records: list[TelemetryRecord],
    selected_indices: list[int],
    flags_by_detector: dict[str, dict[int, bool]],
) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for detector, flags in flags_by_detector.items():
        periods: dict[str, Counter[str]] = {
            session: Counter() for session in SESSION_CATEGORIES
        }
        for index in selected_indices:
            session = _session_for(records[index])
            periods[session]["samples"] += 1
            periods[session]["false_positives"] += int(flags[index])
        report[detector] = {
            session: {
                "samples": periods[session]["samples"],
                "false_positives": periods[session]["false_positives"],
                "false_positive_rate": (
                    periods[session]["false_positives"] / periods[session]["samples"]
                    if periods[session]["samples"]
                    else None
                ),
            }
            for session in SESSION_CATEGORIES
        }
    return report


def _transition_metrics(
    records: list[TelemetryRecord],
    start: int,
    end: int,
    flags_by_detector: dict[str, dict[int, bool]],
) -> dict[str, Any]:
    grouped: dict[str, dict[str, Counter[str]]] = {
        detector: defaultdict(Counter) for detector in flags_by_detector
    }
    for index in range(max(start, 1), end):
        if _session_for(records[index - 1]) == _session_for(records[index]):
            continue
        if index + POST_TRANSITION_SAMPLES >= end:
            continue
        transition = (
            f"{_session_for(records[index - 1])}->{_session_for(records[index])}"
        )
        for detector, flags in flags_by_detector.items():
            values = grouped[detector][transition]
            values["boundaries"] += 1
            values["boundary_samples"] += 1
            values["boundary_false_positives"] += int(flags[index])
            values["subsequent_samples"] += POST_TRANSITION_SAMPLES
            values["subsequent_false_positives"] += sum(
                flags[index + offset]
                for offset in range(1, POST_TRANSITION_SAMPLES + 1)
            )
    return {
        detector: {
            transition: {
                **dict(values),
                "boundary_false_positive_rate": (
                    values["boundary_false_positives"] / values["boundary_samples"]
                    if values["boundary_samples"]
                    else None
                ),
                "subsequent_false_positive_rate": (
                    values["subsequent_false_positives"] / values["subsequent_samples"]
                    if values["subsequent_samples"]
                    else None
                ),
            }
            for transition, values in transitions.items()
        }
        for detector, transitions in grouped.items()
    }


def _event_flags(
    detector: str,
    start: int,
    duration: int,
    magnitude: float,
    records: list[TelemetryRecord],
    phase24_checkpoint: CpuAnomalyDetector,
    phase41: CpuForecastCandidate,
    phase42: RollingResidualCpuForecastCandidate,
    phase43: RollingMedianResidualCpuForecastCandidate,
    model_cpu: list[float],
    residual_by_index: np.ndarray,
) -> tuple[list[bool], bool]:
    simulated_cpu = list(model_cpu)
    phase24 = _clone_phase24_detector(phase24_checkpoint)
    baseline_before = phase24.export_state()
    history_values = [
        float(residual_by_index[index])
        for index in range(max(MINIMUM_HISTORY, start - RESIDUAL_WINDOW_SIZE + 1), start)
    ]
    mean_history: deque[float] = deque(
        history_values, maxlen=RESIDUAL_WINDOW_SIZE
    )
    median_history: deque[float] = deque(
        history_values, maxlen=RESIDUAL_WINDOW_SIZE
    )
    flags: list[bool] = []
    for offset in range(duration):
        index = start + offset
        record = records[index]
        cpu = min(100.0, record.cpu_pct + magnitude)
        simulated_cpu[index] = cpu
        sample = TelemetrySample(
            timestamp=record.timestamp,
            source_label="NSE_SIM",
            cpu_utilization_pct=cpu,
            ram_utilization_pct=record.ram_pct,
            transaction_throughput_tps=record.throughput_tps,
            workload_context={
                "workload_profile": record.workload_profile,
                "session_phase": record.session_phase,
                "anomaly_injected": True,
            },
        )
        if detector == DETECTOR_PHASE24:
            flags.append(phase24.evaluate(sample).is_anomaly)
            continue
        features = feature_vector(
            records, simulated_cpu, index, candidate="forecast"
        )
        if detector == DETECTOR_PHASE41:
            flags.append(phase41.is_anomaly(features, cpu))
        elif detector == DETECTOR_PHASE42:
            mean_history.append(
                float(
                    max(
                        0.0,
                        cpu
                        - phase42.forecaster.model.predict(
                            np.asarray([features], dtype=np.float64)
                        )[0],
                    )
                )
            )
            mean_score = (
                float(np.mean(mean_history))
                if len(mean_history) == RESIDUAL_WINDOW_SIZE
                else None
            )
            flags.append(phase42.is_anomaly(mean_score))
        else:
            median_history.append(
                float(
                    max(
                        0.0,
                        cpu
                        - phase43.forecaster.model.predict(
                            np.asarray([features], dtype=np.float64)
                        )[0],
                    )
                )
            )
            median_score = (
                float(np.median(median_history))
                if len(median_history) == RESIDUAL_WINDOW_SIZE
                else None
            )
            flags.append(phase43.is_anomaly(median_score))
    return flags, phase24.export_state() == baseline_before


def _incident_metrics(
    records: list[TelemetryRecord],
    starts_by_duration: dict[int, dict[str, list[int]]],
    checkpoints: dict[int, CpuAnomalyDetector],
    phase41: CpuForecastCandidate,
    phase42: RollingResidualCpuForecastCandidate,
    phase43: RollingMedianResidualCpuForecastCandidate,
    model_cpu: list[float],
    residual_by_index: np.ndarray,
) -> tuple[dict[str, Any], dict[str, Any]]:
    reports: dict[str, Any] = {detector: {} for detector in DETECTOR_NAMES}
    contamination: dict[str, Any] = {
        detector: {
            "injected_sample_evaluations": 0,
            "injected_update_attempts": 0,
            "injected_update_accepts": 0,
            "injected_update_rejections": 0,
            "baseline_change_events_during_injection": 0,
            "baseline_unchanged_during_injection": True,
            "training_or_validation_injected_rows": 0,
            "suspected_training_targets_excluded": True,
        }
        for detector in DETECTOR_NAMES
    }
    candidates = {
        DETECTOR_PHASE41: phase41,
        DETECTOR_PHASE42: phase42,
        DETECTOR_PHASE43: phase43,
    }
    for duration, periods in starts_by_duration.items():
        for detector in DETECTOR_NAMES:
            reports[detector][str(duration)] = {}
        for period, starts in periods.items():
            for detector in DETECTOR_NAMES:
                reports[detector][str(duration)][period] = {}
            for magnitude in INCIDENT_MAGNITUDES:
                for detector in DETECTOR_NAMES:
                    events: list[dict[str, Any]] = []
                    for start in starts:
                        event_flags, baseline_unchanged = _event_flags(
                            detector,
                            start,
                            duration,
                            magnitude,
                            records,
                            checkpoints[start],
                            candidates.get(DETECTOR_PHASE41),
                            candidates.get(DETECTOR_PHASE42),
                            candidates.get(DETECTOR_PHASE43),
                            model_cpu,
                            residual_by_index,
                        )
                        contamination[detector]["injected_sample_evaluations"] += duration
                        if detector == DETECTOR_PHASE24 and not baseline_unchanged:
                            contamination[detector][
                                "baseline_change_events_during_injection"
                            ] += 1
                            contamination[detector][
                                "baseline_unchanged_during_injection"
                            ] = False
                        offsets = [
                            offset for offset, flagged in enumerate(event_flags) if flagged
                        ]
                        actual_increases = [
                            min(100.0, records[start + offset].cpu_pct + magnitude)
                            - records[start + offset].cpu_pct
                            for offset in range(duration)
                        ]
                        events.append(
                            {
                                "detected": bool(offsets),
                                "detected_samples": len(offsets),
                                "delay_samples": offsets[0] if offsets else None,
                                "actual_cpu_increase_points": statistics.mean(
                                    actual_increases
                                ),
                            }
                        )
                    total_incidents = len(events)
                    detected_incidents = sum(int(event["detected"]) for event in events)
                    incident_samples = total_incidents * duration
                    detected_samples = sum(
                        event["detected_samples"] for event in events
                    )
                    delays = [
                        event["delay_samples"]
                        for event in events
                        if event["delay_samples"] is not None
                    ]
                    reports[detector][str(duration)][period][
                        f"+{magnitude:g}"
                    ] = {
                        "incidents": total_incidents,
                        "detected_incidents": detected_incidents,
                        "missed_incidents": total_incidents - detected_incidents,
                        "incident_detection_rate": (
                            detected_incidents / total_incidents
                            if total_incidents
                            else None
                        ),
                        "incident_samples": incident_samples,
                        "detected_samples": detected_samples,
                        "sample_detection_rate": (
                            detected_samples / incident_samples
                            if incident_samples
                            else None
                        ),
                        "mean_detection_delay_samples": (
                            statistics.mean(delays) if delays else None
                        ),
                        "mean_detection_delay_seconds": (
                            statistics.mean(delays) * 60 if delays else None
                        ),
                        "mean_actual_cpu_increase_points": (
                            statistics.mean(
                                event["actual_cpu_increase_points"] for event in events
                            )
                            if events
                            else None
                        ),
                        "requested_cpu_increase_points": magnitude,
                    }
    return reports, contamination


def _evaluate_dataset(
    dataset_path: Path,
    cutoff_utc: datetime = DEFAULT_CUTOFF_UTC,
) -> dict[str, Any]:
    records, dataset_metadata = load_records(dataset_path, cutoff_utc)
    split = chronological_split(records)
    holdout_start = split["validation_end_index"]
    if holdout_start >= len(records):
        raise ValueError("Dataset leaves no untouched holdout.")
    (
        phase41,
        phase42,
        phase43,
        calibration,
        model_cpu,
        forecast_features,
        residual_by_index,
        training_screen,
    ) = _fit_and_calibrate(records, split)
    starts_by_duration = {
        duration: _incident_starts(records, holdout_start, duration)
        for duration in INCIDENT_DURATIONS
    }
    all_incident_starts = {
        index
        for period_starts in starts_by_duration.values()
        for starts in period_starts.values()
        for index in starts
    }
    phase24_flags, checkpoints, phase24_contamination = _phase24_full_holdout(
        records, split, all_incident_starts
    )
    forecast_flags = _forecast_holdout_flags(
        records,
        split,
        phase41,
        phase42,
        phase43,
        forecast_features,
        residual_by_index,
        training_screen,
    )
    flags_by_detector: dict[str, dict[int, bool]] = {
        DETECTOR_PHASE24: phase24_flags,
        **forecast_flags,
    }
    selected_indices = _normal_scoring_indices(records, holdout_start)
    full_normal = _all_normal_metrics(
        records, holdout_start, len(records), flags_by_detector
    )
    sampled_normal = _selected_normal_metrics(
        records, selected_indices, flags_by_detector
    )
    full_transitions = _transition_metrics(
        records, holdout_start, len(records), flags_by_detector
    )
    sampled_transitions = _transition_metrics(
        records,
        holdout_start,
        len(records),
        {
            detector: {
                index: flags[index] for index in selected_indices
            }
            for detector, flags in flags_by_detector.items()
        },
    )
    incidents, injection_checks = _incident_metrics(
        records,
        starts_by_duration,
        checkpoints,
        phase41,
        phase42,
        phase43,
        model_cpu,
        residual_by_index,
    )
    injection_checks[DETECTOR_PHASE24].update(phase24_contamination)
    for detector in (DETECTOR_PHASE41, DETECTOR_PHASE42, DETECTOR_PHASE43):
        injection_checks[detector]["model_updates_during_holdout"] = 0
        injection_checks[detector]["baseline_change_events_during_injection"] = 0
        injection_checks[detector]["baseline_unchanged_during_injection"] = True
    return {
        "dataset": dataset_metadata,
        "split": {
            **split,
            "training_samples": split["train_end_index"],
            "validation_samples": (
                split["validation_end_index"] - split["train_end_index"]
            ),
            "holdout_samples": len(records) - holdout_start,
            "training_session_counts": _session_counts(
                records[: split["train_end_index"]]
            ),
            "validation_session_counts": _session_counts(
                records[split["train_end_index"] : split["validation_end_index"]]
            ),
            "holdout_session_counts": _session_counts(records[holdout_start:]),
            "normal_scored_samples_full_holdout": len(records) - holdout_start,
            "normal_scored_samples_sampled_windows": len(selected_indices),
            "sampled_windows_per_session_local_date": NORMAL_WINDOW_SAMPLES,
            "transition_post_samples": POST_TRANSITION_SAMPLES,
            "holdout_last_local_day_is_partial": (
                records[-1].timestamp.astimezone(INDIA_TIMEZONE).time().isoformat()
                != "23:59:00"
            ),
        },
        "training_screen": training_screen,
        "validation_calibration": calibration,
        "holdout_normal_full": full_normal,
        "holdout_normal_sampled": sampled_normal,
        "holdout_transition_false_positives_full": full_transitions,
        "holdout_transition_false_positives_sampled": sampled_transitions,
        "holdout_incidents": incidents,
        "baseline_contamination": injection_checks,
    }


def build_report(dataset_paths: tuple[Path, ...] = DEFAULT_DATASETS) -> dict[str, Any]:
    if not dataset_paths:
        raise ValueError("At least one dataset is required.")
    datasets = {path.parent.name: _evaluate_dataset(path) for path in dataset_paths}
    if len(datasets) != len(dataset_paths):
        raise ValueError("Dataset directory names must be unique.")
    if "reference_v5" not in datasets:
        raise ValueError("The new untouched reference_v5 holdout is required.")
    return {
        "report_version": REPORT_VERSION,
        "synthetic_only": True,
        "methodology": {
            "phase2_4_detector_modified": False,
            "phase4_1_candidate_modified": False,
            "phase4_2_candidate_modified": False,
            "production_or_database_changes": False,
            "primary_metric": "CPU utilization percentage points",
            "contextual_inputs": [
                "RAM utilization percent",
                "log transaction throughput",
            ],
            "market_schedule": "09:15-15:30",
            "timezone": "Asia/Kolkata",
            "sample_interval_seconds": 60,
            "candidate_phase43": (
                "Same HistGradientBoosting CPU forecast and feature matrix as "
                "Phase 4.1/4.2; score is the median of five causal positive CPU "
                "prediction residuals. Threshold is calibrated on clean "
                "validation windows only."
            ),
            "suspected_sample_handling": (
                "Apply the training-only robust CPU screen to all chronological "
                "partitions. Suspected CPU values are replaced in lag-feature "
                "history using only previously accepted CPU values; suspected "
                "validation target rows and rolling windows are excluded from "
                "calibration. The model and detector baselines are never updated "
                "from these replacements."
            ),
            "diagnosis": {
                "reference_v3_phase42_weekday_off_session_false_positives": "24/106",
                "reference_v3_phase42_daily_first_window_false_positives": "2",
                "reference_v3_phase42_transition_only_false_positives": "22",
                "reference_v3_validation_raw_residual_lag1_autocorrelation": 0.014,
                "reference_v3_validation_rolling_mean_lag1_autocorrelation": 0.809,
                "note": (
                    "Observed transition concentration and autocorrelation are "
                    "diagnostic evidence, not proof that rolling aggregation is "
                    "the sole cause. The Phase 4.3 statistic is predeclared; its "
                    "parameters are not changed after new holdout evaluation."
                ),
            },
            "chronological_split": (
                "60% training, 20% validation/calibration and 20% untouched "
                "holdout by complete Asia/Kolkata local calendar dates."
            ),
            "validation_calibration": {
                "target_quantile_false_positive_rate": (
                    TARGET_VALIDATION_FALSE_POSITIVE_RATE
                ),
                "suspected_validation_screen": (
                    "Apply the training CPU median ± 6 scaled MAD screen; exclude "
                    "suspected validation target rows and rolling windows that "
                    "contain any suspected sample."
                ),
                "holdout_used_for_model_or_threshold_selection": False,
                "session_specific_thresholds": False,
            },
            "incident_definition": (
                "Apply +5/+15/+30 CPU percentage points, capped at 100%, for "
                "1 or 20 consecutive one-minute samples; preserve the timestamp, "
                "RAM, throughput and session context. Use the same first eligible "
                "per-local-date/per-session and transition windows for every "
                "detector. Incident scenarios are independently replayed."
            ),
            "normal_scoring": {
                "full_holdout": (
                    "Every eligible holdout row is evaluated chronologically; "
                    "all four detectors have the same records and denominators."
                ),
                "sampled_holdout": (
                    f"Also report the subset used in Phase 4.2: first "
                    f"{NORMAL_WINDOW_SAMPLES} contiguous samples per session/local "
                    "date plus transition boundaries and the following "
                    f"{POST_TRANSITION_SAMPLES} samples. These are a subset of "
                    "full-holdout flags, not a separate simulation."
                ),
                "transition_accounting": (
                    "Count the exact boundary row separately from the next ten "
                    "normal samples."
                ),
            },
            "phase24_control": (
                "Unmodified detector initialized using its deterministic synthetic "
                "reference baseline ending at the first holdout timestamp. It "
                "processes every holdout record sequentially and updates only "
                "eligible non-flagged normal records. Incident rows are evaluated "
                "but never passed to its baseline updater."
            ),
            "new_dataset": {
                "version": "reference_v5",
                "seed": 4319,
                "start_date_local": "2026-08-31",
                "days": 42,
                "sample_interval_seconds": 60,
                "source_label": "NSE_SIM",
                "synthetic_only": True,
                "independent_generation_seed_verified": True,
            },
            "supersedes_phase4_3_cpu_forecast_v1": (
                "The v1 report is preserved as an exploratory comparison. The "
                "v2 protocol additionally replaces suspected post-training CPU "
                "values before forming lag features and uses a separate "
                "reference_v5 holdout. No candidate parameter was changed or "
                "selected using the v1 holdout results."
            ),
            "existing_holdout_status": {
                "reference_v2": "Previously used; comparison context only.",
                "reference_v3": (
                    "Previously inspected for diagnosis; not independent "
                    "confirmation of the new candidate."
                ),
                "reference_v4": (
                    "Evaluated in the preserved Phase 4.3 v1 report; comparison "
                    "context only."
                ),
                "reference_v5": (
                    "Newly generated with an unused documented seed; its "
                    "chronological holdout is untouched until this fixed evaluation."
                ),
            },
            "real_exchange_data": False,
        },
        "phase2_4_historical_acceptance_context": {
            "source_report": "data/evaluations/phase3_5c_evaluation_v1.json",
            "note": (
                "Historical acceptance results are preserved and are not restated "
                "as same-data Phase 4.3 measurements."
            ),
        },
        "datasets": datasets,
    }


def validate_report(report: dict[str, Any]) -> None:
    if report.get("report_version") != REPORT_VERSION:
        raise ValueError("Unexpected Phase 4.3 report version.")
    methodology = report["methodology"]
    if any(
        methodology[key]
        for key in (
            "phase2_4_detector_modified",
            "phase4_1_candidate_modified",
            "phase4_2_candidate_modified",
            "production_or_database_changes",
        )
    ):
        raise ValueError("Protected detector or production code was modified.")
    if methodology["validation_calibration"][
        "holdout_used_for_model_or_threshold_selection"
    ]:
        raise ValueError("Holdout data cannot be used for model selection.")
    if methodology["validation_calibration"]["session_specific_thresholds"]:
        raise ValueError("Session-specific thresholds are prohibited.")
    if methodology["real_exchange_data"] or not report["synthetic_only"]:
        raise ValueError("The report must identify all data as synthetic.")
    datasets = report["datasets"]
    if "reference_v5" not in datasets:
        raise ValueError("The report requires the untouched reference_v5 dataset.")
    required_detectors = set(DETECTOR_NAMES)
    for dataset_name, dataset in datasets.items():
        if dataset["dataset"]["source_labels"] != ["NSE_SIM"]:
            raise ValueError(f"{dataset_name} is missing the NSE_SIM label.")
        if dataset["dataset"]["injected_rows"] != 0:
            raise ValueError(f"{dataset_name} contains injection markers.")
        split = dataset["split"]
        if any(
            split[key] <= 0
            for key in ("training_samples", "validation_samples", "holdout_samples")
        ):
            raise ValueError(f"{dataset_name} has an empty chronological partition.")
        for report_key in (
            "holdout_normal_full",
            "holdout_normal_sampled",
            "holdout_transition_false_positives_full",
            "holdout_transition_false_positives_sampled",
            "holdout_incidents",
            "baseline_contamination",
        ):
            if set(dataset[report_key]) != required_detectors:
                raise ValueError(
                    f"{dataset_name}/{report_key} is missing a detector result."
                )
        for report_key in ("holdout_normal_full", "holdout_normal_sampled"):
            expected_counts: dict[str, int] | None = None
            for detector, periods in dataset[report_key].items():
                if set(periods) != set(SESSION_CATEGORIES):
                    raise ValueError(f"{dataset_name}/{detector} has missing sessions.")
                counts = {
                    session: metrics["samples"]
                    for session, metrics in periods.items()
                }
                if expected_counts is None:
                    expected_counts = counts
                elif counts != expected_counts:
                    raise ValueError(
                        f"{dataset_name}/{report_key} has mismatched denominators."
                    )
                for metrics in periods.values():
                    if not 0 <= metrics["false_positives"] <= metrics["samples"]:
                        raise ValueError("Invalid normal false-positive counts.")
                    expected_rate = (
                        metrics["false_positives"] / metrics["samples"]
                        if metrics["samples"]
                        else None
                    )
                    actual_rate = metrics["false_positive_rate"]
                    if expected_rate is None:
                        if actual_rate is not None:
                            raise ValueError("Empty session rates must be null.")
                    elif not math.isclose(
                        actual_rate, expected_rate, rel_tol=1e-12, abs_tol=1e-12
                    ):
                        raise ValueError("Normal false-positive rates are inconsistent.")
                sample_total = sum(metrics["samples"] for metrics in periods.values())
                expected_total = split[
                    "holdout_samples"
                    if report_key == "holdout_normal_full"
                    else "normal_scored_samples_sampled_windows"
                ]
                if sample_total != expected_total:
                    raise ValueError(
                        f"{dataset_name}/{report_key} sample total is inconsistent."
                    )
        for detector in required_detectors:
            contamination = dataset["baseline_contamination"][detector]
            if any(
                contamination[key] != 0
                for key in (
                    "injected_update_attempts",
                    "injected_update_accepts",
                    "injected_update_rejections",
                    "training_or_validation_injected_rows",
                )
            ):
                raise ValueError(f"{dataset_name}/{detector} accepted an injection.")
            for duration in map(str, INCIDENT_DURATIONS):
                if duration not in dataset["holdout_incidents"][detector]:
                    raise ValueError(f"{dataset_name}/{detector} is missing incidents.")
                periods = dataset["holdout_incidents"][detector][duration]
                for metrics in periods.values():
                    if set(metrics) != {f"+{value:g}" for value in INCIDENT_MAGNITUDES}:
                        raise ValueError("Incident magnitude coverage is incomplete.")
                    for result in metrics.values():
                        incidents = result["incidents"]
                        detected = result["detected_incidents"]
                        samples = result["incident_samples"]
                        detected_samples = result["detected_samples"]
                        if not 0 <= detected <= incidents:
                            raise ValueError("Incident detection counts are inconsistent.")
                        if not 0 <= detected_samples <= samples:
                            raise ValueError("Incident sample counts are inconsistent.")
                        if result["missed_incidents"] != incidents - detected:
                            raise ValueError("Incident misses are inconsistent.")
                        expected_incident_rate = detected / incidents if incidents else None
                        expected_sample_rate = (
                            detected_samples / samples if samples else None
                        )
                        if result["incident_detection_rate"] != expected_incident_rate:
                            raise ValueError("Incident detection rate is inconsistent.")
                        if result["sample_detection_rate"] != expected_sample_rate:
                            raise ValueError("Incident sample rate is inconsistent.")
        for detector in (DETECTOR_PHASE41, DETECTOR_PHASE42, DETECTOR_PHASE43):
            if detector not in dataset["validation_calibration"]:
                raise ValueError("A forecast candidate lacks validation calibration.")


def write_report(report: dict[str, Any], output_path: Path) -> None:
    validate_report(report)
    with output_path.open("x", encoding="utf-8", newline="\n") as report_file:
        json.dump(report, report_file, indent=2, sort_keys=True)
        report_file.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datasets", nargs="+", type=Path, default=DEFAULT_DATASETS)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT_PATH)
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"Refusing to overwrite existing report: {args.output}")
    report = build_report(tuple(args.datasets))
    write_report(report, args.output)
    print(
        json.dumps(
            {
                "report": str(args.output),
                "datasets": {
                    name: {
                        "split": result["split"],
                        "holdout_normal_full": result["holdout_normal_full"],
                    }
                    for name, result in report["datasets"].items()
                },
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
