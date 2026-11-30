"""Controlled Phase 4.2 evaluation of the Phase 2.4 control and CPU forecasts."""

import argparse
import csv
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import hashlib
import json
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
from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.evaluation_phase41 import (
    DEFAULT_CUTOFF_UTC,
    MINIMUM_HISTORY,
    SESSION_CATEGORIES,
    _development_normal_mask,
    chronological_split,
)
from telemetry.generator import TelemetrySample

REPORT_VERSION = "phase4_2_cpu_forecast_v2"
DEFAULT_REPORT_PATH = Path("data/evaluations") / f"{REPORT_VERSION}.json"
DEFAULT_DATASETS = (
    Path("data/reference_v2/samples.csv"),
    Path("data/reference_v3/samples.csv"),
)
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
DETECTOR_PHASE24 = "phase2_4_control"
DETECTOR_PHASE41 = "cpu_forecast_phase4_1"
DETECTOR_PHASE42 = "cpu_forecast_phase4_2_rolling_residual"
DETECTOR_NAMES = (DETECTOR_PHASE24, DETECTOR_PHASE41, DETECTOR_PHASE42)
INCIDENT_MAGNITUDES = (5.0, 15.0, 30.0)
INCIDENT_DURATIONS = (1, 20)
SESSION_WINDOWS = parse_market_sessions("09:15-15:30")
NORMAL_WINDOW_SAMPLES = 10
POST_TRANSITION_SAMPLES = 10


def _session_for(record: TelemetryRecord) -> str:
    return record.report_session


def load_records(
    dataset_path: Path,
    cutoff_utc: datetime = DEFAULT_CUTOFF_UTC,
) -> tuple[list[TelemetryRecord], dict[str, Any]]:
    if cutoff_utc.tzinfo is None or cutoff_utc.utcoffset() is None:
        raise ValueError("Dataset cutoff must be timezone-aware.")
    manifest_path = dataset_path.parent / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    digest = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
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
            if timestamp > cutoff_utc.astimezone(timezone.utc):
                excluded_future_rows += 1
                continue
            context = json.loads(row["workload_context_json"])
            if context.get("anomaly_injected") is True:
                raise ValueError("Development or holdout data contains injections.")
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
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "csv_sha256": digest,
        "generation_settings": manifest["generation_settings"],
        "cutoff_inclusive_utc": cutoff_utc.astimezone(timezone.utc).isoformat(),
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
    raw_training_cpu = [record.cpu_pct for record in records[:train_end_index]]
    accepted_mask, screen = _development_normal_mask(raw_training_cpu)
    model_cpu = [record.cpu_pct for record in records]
    accepted_history: list[float] = []
    for index in range(train_end_index):
        cpu = raw_training_cpu[index]
        if accepted_mask[index]:
            accepted_history.append(cpu)
        else:
            if accepted_history:
                model_cpu[index] = statistics.median(accepted_history)
            screen["causal_replacements"] = screen.get("causal_replacements", 0) + 1
    screen["replaced_suspected_values_in_lag_history"] = int(
        screen["excluded_suspected_rows"]
    )
    screen["replacement_rule"] = (
        "Replace each suspected training CPU value with the median of previously "
        "accepted training CPU values; no later training observation is used."
    )
    if not accepted_history:
        raise ValueError("No clean causal training CPU history remains.")
    return model_cpu, accepted_mask, screen


def _fit_forecasters(
    records: list[TelemetryRecord], split: dict[str, Any]
) -> tuple[
    CpuForecastCandidate,
    RollingResidualCpuForecastCandidate,
    dict[str, Any],
    list[float],
    dict[int, float],
    dict[str, Any],
]:
    train_end_index = split["train_end_index"]
    validation_end_index = split["validation_end_index"]
    model_cpu, train_mask, training_screen = _causal_training_values(
        records, train_end_index
    )
    forecast_features, _, targets = feature_matrices(records, model_cpu)
    train_feature_end = train_end_index - MINIMUM_HISTORY
    validation_feature_end = validation_end_index - MINIMUM_HISTORY
    if train_feature_end <= 0 or validation_feature_end <= train_feature_end:
        raise ValueError("Chronological split leaves insufficient feature rows.")
    feature_train_mask = train_mask[MINIMUM_HISTORY:train_end_index]
    x_train = forecast_features[:train_feature_end][feature_train_mask]
    y_train = targets[:train_feature_end][feature_train_mask]
    x_validation = forecast_features[train_feature_end:validation_feature_end]
    y_validation = targets[train_feature_end:validation_feature_end]

    original = CpuForecastCandidate()
    original.fit(x_train, y_train)
    original_threshold = original.calibrate(x_validation, y_validation)
    original_validation_scores = original.residual_scores(
        x_validation, y_validation
    )

    rolling = RollingResidualCpuForecastCandidate()
    rolling.fit(x_train, y_train)
    rolling_validation_scores = rolling.calibrate(x_validation, y_validation)

    rolling_residual_by_index: dict[int, float] = {}
    all_residuals = rolling.residual_scores(forecast_features, targets)
    for feature_index, residual in enumerate(all_residuals):
        record_index = feature_index + MINIMUM_HISTORY
        rolling_residual_by_index[record_index] = float(residual)
    validation_false_positives_original = int(
        np.count_nonzero(original_validation_scores > original_threshold)
    )
    validation_false_positives_rolling = int(
        np.count_nonzero(
            rolling_validation_scores
            > (rolling.threshold if rolling.threshold is not None else float("inf"))
        )
    )
    calibration = {
        DETECTOR_PHASE41: {
            "method": "upper validation quantile of positive one-step CPU residual",
            "threshold_cpu_points": original_threshold,
            "samples": len(original_validation_scores),
            "false_positives": validation_false_positives_original,
            "false_positive_rate": (
                validation_false_positives_original / len(original_validation_scores)
            ),
            "target_quantile_false_positive_rate": TARGET_VALIDATION_FALSE_POSITIVE_RATE,
        },
        DETECTOR_PHASE42: {
            "method": (
                f"upper validation quantile of the mean of {RESIDUAL_WINDOW_SIZE} "
                "consecutive causal positive CPU residuals"
            ),
            "threshold_cpu_points": rolling.threshold,
            "samples": len(rolling_validation_scores),
            "false_positives": validation_false_positives_rolling,
            "false_positive_rate": (
                validation_false_positives_rolling / len(rolling_validation_scores)
            ),
            "target_quantile_false_positive_rate": TARGET_VALIDATION_FALSE_POSITIVE_RATE,
            "validation_warmup_samples_not_scored": RESIDUAL_WINDOW_SIZE - 1,
        },
    }
    return (
        original,
        rolling,
        calibration,
        model_cpu,
        rolling_residual_by_index,
        training_screen,
    )


def _telemetry_sample(record: TelemetryRecord, *, injected: bool = False) -> TelemetrySample:
    return TelemetrySample(
        timestamp=record.timestamp,
        source_label="NSE_SIM",
        cpu_utilization_pct=record.cpu_pct,
        ram_utilization_pct=record.ram_pct,
        transaction_throughput_tps=record.throughput_tps,
        workload_context={
            "workload_profile": record.workload_profile,
            "session_phase": record.session_phase,
            "anomaly_injected": injected,
        },
    )


def _new_phase24_detector(first_timestamp: datetime) -> CpuAnomalyDetector:
    return CpuAnomalyDetector(
        build_reference_baselines(SESSION_WINDOWS, end_time=first_timestamp)
    )


def _clone_phase24_detector(detector: CpuAnomalyDetector) -> CpuAnomalyDetector:
    return CpuAnomalyDetector(
        detector.export_state(),
        configuration=detector.export_configuration(),
        residual_history=detector.export_residual_history(),
        baseline_quarantine=detector.export_baseline_quarantine(),
        last_evaluation_timestamps=detector.export_last_evaluation_timestamps(),
        suspect_residual_history=detector.export_suspect_residual_history(),
    )


def _candidate_flags_for_holdout(
    records: list[TelemetryRecord],
    selected_indices: list[int],
    original: CpuForecastCandidate,
    rolling: RollingResidualCpuForecastCandidate,
    model_cpu: list[float],
    rolling_residual_by_index: dict[int, float],
) -> dict[str, dict[int, bool]]:
    forecast_features, _, _ = feature_matrices(records, model_cpu)
    flags: dict[str, dict[int, bool]] = {
        DETECTOR_PHASE41: {},
        DETECTOR_PHASE42: {},
    }
    rolling_history: deque[float] = deque(maxlen=RESIDUAL_WINDOW_SIZE)
    previous_index: int | None = None
    for index in selected_indices:
        if previous_index is None or (
            records[index].timestamp - records[previous_index].timestamp
        ).total_seconds() > 60:
            rolling_history.clear()
            rolling_history.extend(
                rolling_residual_by_index[prior_index]
                for prior_index in range(
                    max(MINIMUM_HISTORY, index - RESIDUAL_WINDOW_SIZE + 1), index
                )
            )
        features = forecast_features[index - MINIMUM_HISTORY]
        record = records[index]
        flags[DETECTOR_PHASE41][index] = original.is_anomaly(
            features, record.cpu_pct
        )
        score = rolling.score_with_history(features, record.cpu_pct, rolling_history)
        flags[DETECTOR_PHASE42][index] = rolling.is_anomaly(score)
        previous_index = index
    return flags


def _phase24_normal_flags_and_checkpoints(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    selected_indices: list[int],
    incident_starts: set[int],
) -> tuple[dict[int, bool], dict[int, CpuAnomalyDetector], dict[str, int]]:
    holdout_start = split["validation_end_index"]
    detector = _new_phase24_detector(records[holdout_start].timestamp)
    flags: dict[int, bool] = {}
    checkpoints: dict[int, CpuAnomalyDetector] = {}
    updates = {"accepted_normal_updates": 0, "rejected_flagged_normal_updates": 0}
    for index in selected_indices:
        record = records[index]
        if index in incident_starts:
            checkpoints[index] = _clone_phase24_detector(detector)
        sample = _telemetry_sample(record)
        result = detector.evaluate(sample)
        flags[index] = result.is_anomaly
        if not result.is_anomaly:
            detector.update_baseline(sample, result)
            updates["accepted_normal_updates"] += 1
        else:
            updates["rejected_flagged_normal_updates"] += 1
    return flags, checkpoints, updates


def _normal_metrics(
    records: list[TelemetryRecord],
    selected_indices: list[int],
    flags_by_detector: dict[str, dict[int, bool]],
) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for detector, flags in flags_by_detector.items():
        by_session: dict[str, Counter[str]] = {
            session: Counter() for session in SESSION_CATEGORIES
        }
        for index in selected_indices:
            flagged = flags[index]
            session = _session_for(records[index])
            by_session[session]["samples"] += 1
            by_session[session]["false_positives"] += int(flagged)
        report[detector] = {
            session: {
                "samples": by_session[session]["samples"],
                "false_positives": by_session[session]["false_positives"],
                "false_positive_rate": (
                    by_session[session]["false_positives"]
                    / by_session[session]["samples"]
                    if by_session[session]["samples"]
                    else None
                ),
            }
            for session in SESSION_CATEGORIES
        }
    return report


def _transition_metrics(
    records: list[TelemetryRecord],
    start: int,
    flags_by_detector: dict[str, dict[int, bool]],
) -> dict[str, Any]:
    grouped: dict[str, dict[str, Counter[str]]] = {
        detector: defaultdict(Counter) for detector in flags_by_detector
    }
    for index in range(max(start, 1), len(records)):
        before = _session_for(records[index - 1])
        after = _session_for(records[index])
        if before == after or index + POST_TRANSITION_SAMPLES >= len(records):
            continue
        if index not in next(iter(flags_by_detector.values()), {}):
            continue
        transition = f"{before}->{after}"
        for detector, flags in flags_by_detector.items():
            result = grouped[detector][transition]
            result["boundaries"] += 1
            result["boundary_samples"] += 1
            result["boundary_false_positives"] += int(flags[index])
            result["subsequent_samples"] += POST_TRANSITION_SAMPLES
            result["subsequent_false_positives"] += sum(
                flags.get(index + offset, False)
                for offset in range(1, POST_TRANSITION_SAMPLES + 1)
            )
    return {
        detector: {
            transition: {
                **dict(metrics),
                "boundary_false_positive_rate": (
                    metrics["boundary_false_positives"] / metrics["boundary_samples"]
                    if metrics["boundary_samples"]
                    else None
                ),
                "subsequent_false_positive_rate": (
                    metrics["subsequent_false_positives"]
                    / metrics["subsequent_samples"]
                    if metrics["subsequent_samples"]
                    else None
                ),
            }
            for transition, metrics in transitions.items()
        }
        for detector, transitions in grouped.items()
    }


def _incident_starts(
    records: list[TelemetryRecord], holdout_start: int, duration: int
) -> dict[str, list[int]]:
    starts: dict[str, list[int]] = {
        f"session:{session}": [] for session in SESSION_CATEGORIES
    }
    seen_dates: dict[str, set[str]] = {key: set() for key in starts}
    for index in range(holdout_start, len(records) - duration + 1):
        session = _session_for(records[index])
        key = f"session:{session}"
        local_date = records[index].timestamp.astimezone(INDIA_TIMEZONE).date().isoformat()
        window = records[index : index + duration]
        if local_date in seen_dates[key] or any(
            _session_for(item) != session
            or (item.timestamp - window[offset - 1].timestamp).total_seconds() != 60
            for offset, item in enumerate(window)
            if offset
        ):
            continue
        starts[key].append(index)
        seen_dates[key].add(local_date)

    transition_dates: dict[str, set[str]] = {}
    for index in range(max(holdout_start, 1), len(records) - duration + 1):
        before = _session_for(records[index - 1])
        after = _session_for(records[index])
        if before == after:
            continue
        key = f"transition:{before}->{after}"
        local_date = records[index].timestamp.astimezone(INDIA_TIMEZONE).date().isoformat()
        dates = transition_dates.setdefault(key, set())
        if local_date not in dates:
            starts.setdefault(key, []).append(index)
            dates.add(local_date)
    return starts


def _event_flags(
    detector_name: str,
    start: int,
    duration: int,
    magnitude: float,
    records: list[TelemetryRecord],
    phase24_checkpoint: CpuAnomalyDetector,
    original: CpuForecastCandidate,
    rolling: RollingResidualCpuForecastCandidate,
    model_cpu: list[float],
    residual_by_index: dict[int, float],
) -> tuple[list[bool], bool]:
    simulated_cpu = list(model_cpu)
    phase24 = _clone_phase24_detector(phase24_checkpoint)
    phase24_baseline_before = phase24.export_state()
    residual_history = deque(
        (
            residual_by_index[index]
            for index in range(
                max(MINIMUM_HISTORY, start - RESIDUAL_WINDOW_SIZE + 1), start
            )
        ),
        maxlen=RESIDUAL_WINDOW_SIZE,
    )
    flags: list[bool] = []
    for offset in range(duration):
        index = start + offset
        record = records[index]
        incident_cpu = min(100.0, record.cpu_pct + magnitude)
        simulated_cpu[index] = incident_cpu
        sample = TelemetrySample(
            timestamp=record.timestamp,
            source_label="NSE_SIM",
            cpu_utilization_pct=incident_cpu,
            ram_utilization_pct=record.ram_pct,
            transaction_throughput_tps=record.throughput_tps,
            workload_context={
                "workload_profile": record.workload_profile,
                "session_phase": record.session_phase,
                "anomaly_injected": True,
            },
        )
        if detector_name == DETECTOR_PHASE24:
            result = phase24.evaluate(sample)
            flags.append(result.is_anomaly)
        else:
            features = feature_vector(
                records, simulated_cpu, index, candidate="forecast"
            )
            if detector_name == DETECTOR_PHASE41:
                flags.append(original.is_anomaly(features, incident_cpu))
            else:
                score = rolling.score_with_history(
                    features, incident_cpu, residual_history
                )
                flags.append(rolling.is_anomaly(score))
    return flags, phase24.export_state() == phase24_baseline_before


def _incident_metrics(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    incident_starts: dict[str, list[int]],
    checkpoints: dict[int, CpuAnomalyDetector],
    original: CpuForecastCandidate,
    rolling: RollingResidualCpuForecastCandidate,
    model_cpu: list[float],
    residual_by_index: dict[int, float],
) -> tuple[dict[str, Any], dict[str, Any]]:
    results: dict[str, Any] = {detector: {} for detector in DETECTOR_NAMES}
    injected_sample_evaluations: Counter[str] = Counter()
    baseline_change_events: Counter[str] = Counter()
    for duration, starts_by_period in incident_starts.items():
        duration_samples = int(duration)
        for detector in DETECTOR_NAMES:
            results[detector][str(duration_samples)] = {}
        for period, starts in starts_by_period.items():
            for detector in DETECTOR_NAMES:
                results[detector][str(duration_samples)][period] = {}
            for magnitude in INCIDENT_MAGNITUDES:
                per_detector: dict[str, list[dict[str, Any]]] = {
                    detector: [] for detector in DETECTOR_NAMES
                }
                for start in starts:
                    for detector in DETECTOR_NAMES:
                        event_flags, unchanged = _event_flags(
                            detector,
                            start,
                            duration_samples,
                            magnitude,
                            records,
                            checkpoints[start],
                            original,
                            rolling,
                            model_cpu,
                            residual_by_index,
                        )
                        injected_sample_evaluations[detector] += duration_samples
                        if detector == DETECTOR_PHASE24:
                            baseline_change_events[detector] += int(not unchanged)
                        offsets = [
                            offset for offset, flagged in enumerate(event_flags) if flagged
                        ]
                        actual_increases = [
                            min(100.0, records[start + offset].cpu_pct + magnitude)
                            - records[start + offset].cpu_pct
                            for offset in range(duration_samples)
                        ]
                        per_detector[detector].append(
                            {
                                "start_index": start,
                                "detected": bool(offsets),
                                "detected_samples": len(offsets),
                                "delay_samples": offsets[0] if offsets else None,
                                "mean_actual_cpu_increase_points": statistics.mean(
                                    actual_increases
                                ),
                            }
                        )
                for detector in DETECTOR_NAMES:
                    events = per_detector[detector]
                    incident_count = len(events)
                    detected_incidents = sum(int(event["detected"]) for event in events)
                    detected_samples = sum(event["detected_samples"] for event in events)
                    sample_total = incident_count * duration_samples
                    delays = [
                        event["delay_samples"]
                        for event in events
                        if event["delay_samples"] is not None
                    ]
                    results[detector][str(duration_samples)][period][
                        f"+{magnitude:g}"
                    ] = {
                        "incidents": incident_count,
                        "detected_incidents": detected_incidents,
                        "missed_incidents": incident_count - detected_incidents,
                        "incident_detection_rate": (
                            detected_incidents / incident_count if incident_count else None
                        ),
                        "incident_samples": sample_total,
                        "detected_samples": detected_samples,
                        "sample_detection_rate": (
                            detected_samples / sample_total if sample_total else None
                        ),
                        "mean_detection_delay_samples": (
                            statistics.mean(delays) if delays else None
                        ),
                        "mean_detection_delay_seconds": (
                            statistics.mean(delays) * 60 if delays else None
                        ),
                        "mean_actual_cpu_increase_points": (
                            statistics.mean(
                                event["mean_actual_cpu_increase_points"]
                                for event in events
                            )
                            if events
                            else None
                        ),
                        "requested_cpu_increase_points": magnitude,
                    }
    contamination = {
        detector: {
            "injected_sample_evaluations": injected_sample_evaluations[detector],
            "injected_update_attempts": 0,
            "injected_update_accepts": 0,
            "injected_update_rejections": 0,
            "baseline_unchanged_during_injection": (
                baseline_change_events[detector] == 0
            ),
            "baseline_change_events_during_injection": baseline_change_events[
                detector
            ],
            "training_or_validation_injected_rows": 0,
            "suspected_training_targets_excluded": True,
        }
        for detector in DETECTOR_NAMES
    }
    return results, contamination


def _evaluate_dataset(
    dataset_path: Path,
    cutoff_utc: datetime = DEFAULT_CUTOFF_UTC,
) -> dict[str, Any]:
    records, metadata = load_records(dataset_path, cutoff_utc)
    split = chronological_split(records)
    if len(records) - split["validation_end_index"] <= 0:
        raise ValueError("Dataset leaves no chronological holdout.")
    original, rolling, calibration, model_cpu, residual_by_index, training_screen = (
        _fit_forecasters(records, split)
    )
    holdout_start = split["validation_end_index"]
    selected_indices = _normal_scoring_indices(records, holdout_start)
    if not selected_indices:
        raise ValueError("No common normal scoring windows remain in the holdout.")
    starts_by_duration = {
        duration: _incident_starts(records, holdout_start, duration)
        for duration in INCIDENT_DURATIONS
    }
    unique_starts = {
        index
        for session_starts in starts_by_duration.values()
        for period_starts in session_starts.values()
        for index in period_starts
    }
    phase24_flags, checkpoints, phase24_updates = (
        _phase24_normal_flags_and_checkpoints(
            records, split, selected_indices, unique_starts
        )
    )
    candidate_flags = _candidate_flags_for_holdout(
        records,
        selected_indices,
        original,
        rolling,
        model_cpu,
        residual_by_index,
    )
    flags_by_detector = {
        DETECTOR_PHASE24: phase24_flags,
        **candidate_flags,
    }
    normal = _normal_metrics(records, selected_indices, flags_by_detector)
    transitions = _transition_metrics(records, holdout_start, flags_by_detector)
    incidents, contamination = _incident_metrics(
        records,
        split,
        starts_by_duration,
        checkpoints,
        original,
        rolling,
        model_cpu,
        residual_by_index,
    )
    contamination[DETECTOR_PHASE24].update(phase24_updates)
    return {
        "dataset": metadata,
        "split": {
            **split,
            "training_samples": split["train_end_index"],
            "validation_samples": (
                split["validation_end_index"] - split["train_end_index"]
            ),
            "holdout_samples": len(records) - holdout_start,
            "holdout_normal_scored_samples": len(selected_indices),
            "holdout_scoring_window_samples_per_session_date": NORMAL_WINDOW_SAMPLES,
            "holdout_post_transition_scoring_samples": POST_TRANSITION_SAMPLES,
            "training_session_counts": _session_counts(
                records[: split["train_end_index"]]
            ),
            "validation_session_counts": _session_counts(
                records[split["train_end_index"] : split["validation_end_index"]]
            ),
            "holdout_session_counts": _session_counts(records[holdout_start:]),
            "holdout_last_local_day_is_partial": (
                records[-1].timestamp.astimezone(INDIA_TIMEZONE).time().isoformat()
                != "23:59:00"
            ),
        },
        "training_screen": training_screen,
        "validation_calibration": calibration,
        "holdout_normal": normal,
        "holdout_transition_false_positives": transitions,
        "holdout_incidents": incidents,
        "baseline_contamination": contamination,
    }


def _session_counts(records: list[TelemetryRecord]) -> dict[str, int]:
    counts = Counter(_session_for(record) for record in records)
    return {session: counts.get(session, 0) for session in SESSION_CATEGORIES}


def _normal_scoring_indices(
    records: list[TelemetryRecord], holdout_start: int
) -> list[int]:
    selected: set[int] = set()
    session_dates: set[tuple[str, str]] = set()
    for index in range(holdout_start, len(records)):
        record = records[index]
        session = _session_for(record)
        local_date = record.timestamp.astimezone(INDIA_TIMEZONE).date().isoformat()
        key = (session, local_date)
        if key in session_dates:
            continue
        session_dates.add(key)
        for offset in range(NORMAL_WINDOW_SAMPLES):
            candidate = index + offset
            if (
                candidate >= len(records)
                or _session_for(records[candidate]) != session
                or (
                    records[candidate].timestamp - records[candidate - 1].timestamp
                ).total_seconds()
                != 60
            ):
                break
            selected.add(candidate)

    for index in range(max(holdout_start, 1), len(records)):
        if (
            _session_for(records[index - 1]) == _session_for(records[index])
            or index + POST_TRANSITION_SAMPLES >= len(records)
        ):
            continue
        selected.update(range(index, index + POST_TRANSITION_SAMPLES + 1))
    return sorted(selected)


def build_report(dataset_paths: tuple[Path, ...] = DEFAULT_DATASETS) -> dict[str, Any]:
    if not dataset_paths:
        raise ValueError("At least one dataset is required.")
    datasets = {path.parent.name: _evaluate_dataset(path) for path in dataset_paths}
    if len(datasets) != len(dataset_paths):
        raise ValueError("Dataset directory names must be unique.")
    return {
        "report_version": REPORT_VERSION,
        "synthetic_only": True,
        "methodology": {
            "phase2_4_detector_modified": False,
            "phase4_1_forecaster_modified": False,
            "production_or_database_changes": False,
            "primary_metric": "CPU utilization percentage points",
            "contextual_inputs": ["RAM utilization percent", "log transaction throughput"],
            "market_schedule": "09:15-15:30",
            "timezone": "Asia/Kolkata",
            "sample_interval_seconds": 60,
            "dataset_generation": {
                "new_dataset_version": "reference_v3",
                "new_dataset_seed": 4203,
                "new_dataset_start_date_local": "2026-08-17",
                "new_dataset_days": 42,
                "new_dataset_interval_seconds": 60,
                "new_dataset_synthetic_label": "NSE_SIM",
                "new_dataset_manifest_modeling_assumptions": True,
            },
            "chronological_split": (
                "60% training, 20% validation/calibration and 20% untouched "
                "holdout by Asia/Kolkata local calendar date."
            ),
            "forecast_models": {
                "phase4_1": (
                    "Unmodified Phase 4.1 HistGradientBoostingRegressor "
                    "architecture and feature set; causal training-only anomaly "
                    "screening and validation calibration are applied in this "
                    "new evaluation."
                ),
                "phase4_2": (
                    "Same forecaster architecture/features as Phase 4.1; flags "
                    "only when the mean of five consecutive causal positive CPU "
                    "residuals exceeds a validation-calibrated threshold."
                ),
                "input_features": [
                    "prior CPU lags and rolling means",
                    "prior CPU changes",
                    "current timestamp cyclic time/day features",
                    "current RAM and log throughput as contextual inputs",
                ],
                "session_specific_thresholds": False,
                "validation_threshold_quantile_false_positive_target": (
                    TARGET_VALIDATION_FALSE_POSITIVE_RATE
                ),
                "threshold_tradeoff_reported": True,
                "holdout_used_for_model_or_threshold_selection": False,
            },
            "incident_definition": (
                "On identical source rows, add +5/+15/+30 CPU percentage points "
                "(capped at 100) for 1 or 20 consecutive one-minute samples; "
                "RAM, throughput, time, and workload context stay unchanged. "
                "For each local date/session, use the first eligible window; "
                "also test the first available window at each transition type. "
                "Incident windows are independent replay scenarios."
            ),
            "transition_definition": (
                "Normal false positives count the exact boundary row separately "
                f"from the next {POST_TRANSITION_SAMPLES} normal samples."
            ),
            "normal_holdout_sampling": (
                f"To keep the unchanged Phase 2.4 control computationally "
                f"tractable, all detectors are scored on the same union of the "
                f"first {NORMAL_WINDOW_SAMPLES} contiguous samples per session "
                "and local date plus each eligible transition boundary and the "
                f"following {POST_TRANSITION_SAMPLES} samples. The full holdout "
                "sizes and selected-row denominators are reported separately."
            ),
            "phase24_control": (
                "Unmodified CpuAnomalyDetector initialized with deterministic "
                "reference baselines ending at the first scored holdout "
                "timestamp; it receives the common selected holdout rows and "
                "updates its baseline only when the detector does not flag "
                "them. Injected scenario rows are evaluated but never passed "
                "to update_baseline. The control does not train on forecast "
                "development or calibration rows."
            ),
            "holdout_scoring_selection": (
                f"Common normal scoring rows are the first {NORMAL_WINDOW_SAMPLES} "
                "contiguous samples per session and local date plus each "
                "session-transition boundary and the following "
                f"{POST_TRANSITION_SAMPLES} samples. The Phase 2.4 control sees "
                "only these selected rows; gaps trigger its unchanged transient "
                "history reset when larger than 60 seconds."
            ),
            "phase24_reference_seed": 20261030,
            "new_synthetic_holdout_independent": True,
            "holdout_used_for_model_or_threshold_selection": False,
            "real_exchange_data": False,
        },
        "phase2_4_historical_acceptance_context": {
            "note": (
                "Established Phase 2.4 acceptance results are preserved in "
                "phase3_5c_evaluation_v1.json and are not restated as a same-data "
                "comparison."
            ),
            "source_report": "data/evaluations/phase3_5c_evaluation_v1.json",
        },
        "datasets": datasets,
    }


def validate_report(report: dict[str, Any]) -> None:
    if report.get("report_version") != REPORT_VERSION:
        raise ValueError("Unexpected Phase 4.2 report version.")
    methodology = report["methodology"]
    if methodology["phase2_4_detector_modified"]:
        raise ValueError("Phase 2.4 detector must remain unchanged.")
    if methodology["phase4_1_forecaster_modified"]:
        raise ValueError("Phase 4.1 forecaster must remain unchanged.")
    if methodology["holdout_used_for_model_or_threshold_selection"]:
        raise ValueError("Holdout cannot be used for model or threshold selection.")
    if methodology["real_exchange_data"] or not report["synthetic_only"]:
        raise ValueError("The evaluation must be explicitly synthetic.")
    if not methodology["new_synthetic_holdout_independent"]:
        raise ValueError("A separate synthetic holdout dataset is required.")
    required = set(DETECTOR_NAMES)
    if not report["datasets"]:
        raise ValueError("The report must include evaluated datasets.")
    for dataset_name, dataset in report["datasets"].items():
        if dataset["dataset"]["source_labels"] != ["NSE_SIM"]:
            raise ValueError(f"{dataset_name} is missing the NSE_SIM label.")
        if dataset["dataset"]["injected_rows"] != 0:
            raise ValueError(f"{dataset_name} contains injection markers.")
        if dataset["split"]["training_samples"] <= 0 or dataset["split"][
            "validation_samples"
        ] <= 0 or dataset["split"]["holdout_samples"] <= 0:
            raise ValueError(f"{dataset_name} has an empty chronological partition.")
        if set(dataset["holdout_normal"]) != required:
            raise ValueError(f"{dataset_name} is missing normal detector results.")
        expected_session_samples: dict[str, int] | None = None
        for detector in required:
            if set(dataset["holdout_normal"][detector]) != set(SESSION_CATEGORIES):
                raise ValueError(f"{dataset_name}/{detector} has incomplete sessions.")
            session_samples = {
                session: metrics["samples"]
                for session, metrics in dataset["holdout_normal"][detector].items()
            }
            if expected_session_samples is None:
                expected_session_samples = session_samples
            elif session_samples != expected_session_samples:
                raise ValueError(
                    f"{dataset_name} detectors scored different normal samples."
                )
            if dataset["baseline_contamination"][detector][
                "injected_update_accepts"
            ] != 0:
                raise ValueError(f"{dataset_name}/{detector} accepted an injection.")
            for metrics in dataset["holdout_normal"][detector].values():
                if not 0 <= metrics["false_positives"] <= metrics["samples"]:
                    raise ValueError("Invalid normal false-positive counts.")
        for duration in map(str, INCIDENT_DURATIONS):
            reference_periods: set[str] | None = None
            for detector in required:
                if duration not in dataset["holdout_incidents"][detector]:
                    raise ValueError(
                        f"{dataset_name}/{detector} is missing incident duration."
                    )
                periods = dataset["holdout_incidents"][detector][duration]
                if reference_periods is None:
                    reference_periods = set(periods)
                elif set(periods) != reference_periods:
                    raise ValueError(
                        f"{dataset_name} detectors received different incident windows."
                    )
                for period_metrics in periods.values():
                    if set(period_metrics) != {f"+{value:g}" for value in INCIDENT_MAGNITUDES}:
                        raise ValueError("Incident magnitude coverage is incomplete.")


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
                        "split": details["split"],
                        "holdout_normal": details["holdout_normal"],
                    }
                    for name, details in report["datasets"].items()
                },
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
