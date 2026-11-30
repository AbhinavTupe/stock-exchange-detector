"""Chronological Phase 4.1 comparison of isolated anomaly candidates."""

import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import statistics
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from telemetry.anomaly_candidates import (
    TARGET_VALIDATION_FALSE_POSITIVE_RATE,
    AdaptiveStatisticalCandidate,
    CpuForecastCandidate,
    IsolationForestCandidate,
    TelemetryRecord,
    feature_matrices,
    feature_vector,
)

REPORT_VERSION = "phase4_1_candidate_comparison_v1"
DEFAULT_REPORT_PATH = (
    Path("data/evaluations") / f"{REPORT_VERSION}.json"
)
DEFAULT_DATASET_PATH = Path("data/reference_v2/samples.csv")
DEFAULT_CUTOFF_UTC = datetime(2026, 10, 29, 9, 33, 41, tzinfo=timezone.utc)
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
TRAIN_DAY_FRACTION = 0.60
VALIDATION_DAY_FRACTION = 0.20
INCIDENT_MAGNITUDES = (5.0, 15.0, 30.0)
INCIDENT_DURATIONS = (1, 20)
SESSION_CATEGORIES = (
    "opening",
    "midday",
    "closing",
    "weekday_off_session",
    "weekend",
)
MINIMUM_HISTORY = 15
TARGET_CONTEXT = "CPU utilization"


def load_reference_records(
    dataset_path: Path, cutoff_utc: datetime = DEFAULT_CUTOFF_UTC
) -> tuple[list[TelemetryRecord], dict[str, Any]]:
    if cutoff_utc.tzinfo is None or cutoff_utc.utcoffset() is None:
        raise ValueError("Dataset cutoff must be timezone-aware.")
    manifest_path = dataset_path.parent / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    digest = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
    if digest != manifest["csv_sha256"]:
        raise ValueError("Reference CSV hash does not match its manifest.")
    records: list[TelemetryRecord] = []
    labels: set[str] = set()
    excluded_future_rows = 0
    with dataset_path.open("r", encoding="utf-8", newline="") as dataset_file:
        reader = csv.DictReader(dataset_file)
        for row in reader:
            timestamp = datetime.fromisoformat(row["timestamp_utc"])
            if timestamp > cutoff_utc.astimezone(timezone.utc):
                excluded_future_rows += 1
                continue
            context = json.loads(row["workload_context_json"])
            if context.get("anomaly_injected") is True:
                raise ValueError("Reference development data contains injection markers.")
            if row["source_label"] != "NSE_SIM":
                raise ValueError("Reference data must be labelled NSE_SIM.")
            labels.add(row["source_label"])
            records.append(
                TelemetryRecord(
                    timestamp=timestamp,
                    cpu_pct=float(row["cpu_utilization_pct"]),
                    ram_pct=float(row["ram_utilization_pct"]),
                    throughput_tps=int(row["transaction_throughput_tps"]),
                    session_phase=str(context["session_phase"]),
                    workload_profile=str(context["workload_profile"]),
                )
            )
    if len(records) <= 3 * MINIMUM_HISTORY:
        raise ValueError("Reference dataset is too small for chronological splits.")
    if any(left.timestamp >= right.timestamp for left, right in zip(records, records[1:])):
        raise ValueError("Reference timestamps must be strictly chronological.")
    if any(
        (right.timestamp - left.timestamp).total_seconds() != 60
        for left, right in zip(records, records[1:])
    ):
        raise ValueError("Reference timestamps must be contiguous at 60-second cadence.")
    if labels != {"NSE_SIM"}:
        raise ValueError("Reference CSV must contain only NSE_SIM samples.")
    metadata = {
        "source": str(dataset_path.resolve()),
        "source_sha256": digest,
        "source_labels": sorted(labels),
        "cutoff_inclusive_utc": cutoff_utc.astimezone(timezone.utc).isoformat(),
        "excluded_future_rows": excluded_future_rows,
        "sample_interval_seconds": 60,
        "synthetic_only": True,
        "injected_rows": 0,
    }
    return records, metadata


def chronological_split(
    records: list[TelemetryRecord],
) -> dict[str, Any]:
    local_dates = sorted(
        {
            record.timestamp.astimezone(INDIA_TIMEZONE).date()
            for record in records
        }
    )
    train_days = max(1, int(len(local_dates) * TRAIN_DAY_FRACTION))
    validation_end_days = max(
        train_days + 1,
        int(len(local_dates) * (TRAIN_DAY_FRACTION + VALIDATION_DAY_FRACTION)),
    )
    validation_end_days = min(validation_end_days, len(local_dates) - 1)
    train_end = local_dates[train_days]
    validation_end = local_dates[validation_end_days]
    train_end_index = next(
        index
        for index, record in enumerate(records)
        if record.timestamp.astimezone(INDIA_TIMEZONE).date() >= train_end
    )
    validation_end_index = next(
        index
        for index, record in enumerate(records)
        if record.timestamp.astimezone(INDIA_TIMEZONE).date() >= validation_end
    )
    if not 0 < train_end_index < validation_end_index < len(records):
        raise ValueError("Chronological split produced an empty partition.")
    return {
        "train_end_index": train_end_index,
        "validation_end_index": validation_end_index,
        "train_start_local_date": local_dates[0].isoformat(),
        "train_end_local_date_exclusive": train_end.isoformat(),
        "validation_end_local_date_exclusive": validation_end.isoformat(),
        "holdout_start_local_date": validation_end.isoformat(),
        "holdout_end_local_date_inclusive": local_dates[-1].isoformat(),
        "local_dates": len(local_dates),
    }


def _session_counts(records: list[TelemetryRecord]) -> dict[str, int]:
    counts = Counter(record.report_session for record in records)
    return {session: counts.get(session, 0) for session in SESSION_CATEGORIES}


def _development_normal_mask(cpu_values: list[float]) -> tuple[np.ndarray, dict[str, Any]]:
    center = statistics.median(cpu_values)
    mad = statistics.median(abs(value - center) for value in cpu_values)
    robust_scale = max(1.4826 * mad, 1.0)
    cutoff = 6.0 * robust_scale
    mask = np.asarray(
        [abs(value - center) <= cutoff for value in cpu_values],
        dtype=bool,
    )
    if int(np.count_nonzero(mask)) < 100:
        raise ValueError("Robust development screening left too few training rows.")
    return mask, {
        "method": "single global CPU median ± 6 scaled MAD",
        "median_cpu_pct": center,
        "scaled_mad_pct": robust_scale,
        "cutoff_deviation_pct": cutoff,
        "development_rows": len(cpu_values),
        "excluded_suspected_rows": int(len(cpu_values) - np.count_nonzero(mask)),
    }


def _fit_candidates(
    records: list[TelemetryRecord], split: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[float]]:
    first_source_index = MINIMUM_HISTORY
    train_end = split["train_end_index"] - first_source_index
    validation_end = split["validation_end_index"] - first_source_index
    if train_end <= 0 or validation_end <= train_end:
        raise ValueError("Insufficient rows for the train/validation partitions.")

    development_cpu = [
        record.cpu_pct for record in records[:split["train_end_index"]]
    ]
    train_mask, training_screen = _development_normal_mask(development_cpu)
    model_cpu_values = [record.cpu_pct for record in records]
    accepted_development_cpu: list[float] = []
    for index, value in enumerate(development_cpu):
        if train_mask[index]:
            accepted_development_cpu.append(value)
        else:
            replacement = (
                statistics.median(accepted_development_cpu)
                if accepted_development_cpu
                else statistics.median(
                    development_cpu[index + 1 :]
                )
            )
            model_cpu_values[index] = replacement
            accepted_development_cpu.append(replacement)
    training_screen["replaced_suspected_values_in_lag_history"] = int(
        training_screen["excluded_suspected_rows"]
    )
    forecast_features, isolation_features, targets = feature_matrices(
        records, model_cpu_values
    )
    x_forecast_train = forecast_features[:train_end]
    x_forecast_validation = forecast_features[train_end:validation_end]
    y_train = targets[:train_end]
    y_validation = targets[train_end:validation_end]
    x_isolation_train = isolation_features[:train_end]
    x_isolation_validation = isolation_features[train_end:validation_end]
    model_train_mask = train_mask[first_source_index:]

    forecast = CpuForecastCandidate()
    forecast.fit(
        x_forecast_train[model_train_mask],
        y_train[model_train_mask],
    )
    forecast_threshold = forecast.calibrate(x_forecast_validation, y_validation)
    forecast_validation_scores = forecast.residual_scores(
        x_forecast_validation, y_validation
    )

    isolation = IsolationForestCandidate()
    isolation.fit(x_isolation_train[model_train_mask])
    isolation_threshold = isolation.calibrate(x_isolation_validation)
    isolation_validation_scores = isolation.anomaly_scores(x_isolation_validation)

    filtered_development_cpu = [
        value for value, include in zip(development_cpu, train_mask) if include
    ]
    validation_cpu = [
        record.cpu_pct
        for record in records[
            split["train_end_index"] : split["validation_end_index"]
        ]
    ]
    adaptive, adaptive_validation_flags = AdaptiveStatisticalCandidate.calibrate(
        filtered_development_cpu, validation_cpu
    )
    candidates = {
        "cpu_forecast": forecast,
        "isolation_forest": isolation,
        "adaptive_statistical": adaptive,
    }
    validation = {
        "cpu_forecast": {
            "threshold": forecast_threshold,
            "samples": len(forecast_validation_scores),
            "false_positives": int(
                np.count_nonzero(forecast_validation_scores > forecast_threshold)
            ),
        },
        "isolation_forest": {
            "threshold": isolation_threshold,
            "samples": len(isolation_validation_scores),
            "false_positives": int(
                np.count_nonzero(isolation_validation_scores > isolation_threshold)
            ),
        },
        "adaptive_statistical": {
            "threshold": adaptive.threshold,
            "samples": len(validation_cpu),
            "false_positives": adaptive_validation_flags,
        },
    }
    return candidates, validation, training_screen, model_cpu_values


def _normal_holdout_results(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    candidates: dict[str, Any],
    model_cpu_values: list[float],
) -> tuple[dict[str, Any], dict[str, list[bool]]]:
    start = split["validation_end_index"]
    forecast, isolation, _ = feature_matrices(records, model_cpu_values)
    feature_start = MINIMUM_HISTORY
    result_flags: dict[str, list[bool]] = {
        name: [] for name in candidates
    }
    per_session: dict[str, dict[str, Counter[str]]] = {
        name: defaultdict(Counter) for name in candidates
    }
    adaptive = candidates["adaptive_statistical"]

    for index in range(start, len(records)):
        record = records[index]
        category = record.report_session
        row_index = index - feature_start
        forecast_row = forecast[row_index]
        isolation_row = isolation[row_index]
        forecast_model = candidates["cpu_forecast"]
        isolation_model = candidates["isolation_forest"]
        flags = {
            "cpu_forecast": forecast_model.is_anomaly(
                forecast_row, record.cpu_pct
            ),
            "isolation_forest": isolation_model.is_anomaly(isolation_row),
            "adaptive_statistical": adaptive.is_anomaly(record.cpu_pct),
        }
        for name, flagged in flags.items():
            result_flags[name].append(flagged)
            per_session[name][category]["samples"] += 1
            per_session[name][category]["false_positives"] += int(flagged)
        adaptive.update(
            record.cpu_pct,
            flagged=flags["adaptive_statistical"],
        )

    report: dict[str, Any] = {}
    for name in candidates:
        report[name] = {
            session: {
                "samples": per_session[name][session]["samples"],
                "false_positives": per_session[name][session]["false_positives"],
                "false_positive_rate": (
                    per_session[name][session]["false_positives"]
                    / per_session[name][session]["samples"]
                    if per_session[name][session]["samples"]
                    else None
                ),
            }
            for session in SESSION_CATEGORIES
        }
    return report, result_flags


def _event_starts(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    *,
    duration: int,
) -> dict[str, list[int]]:
    holdout_start = split["validation_end_index"]
    starts: dict[str, list[int]] = {session: [] for session in SESSION_CATEGORIES}
    seen_dates: dict[str, set[str]] = {
        session: set() for session in SESSION_CATEGORIES
    }
    for index in range(holdout_start, len(records) - duration + 1):
        record = records[index]
        session = record.report_session
        if session not in starts:
            continue
        local_date = record.timestamp.astimezone(INDIA_TIMEZONE).date().isoformat()
        if local_date in seen_dates[session]:
            continue
        window = records[index : index + duration]
        if any(
            item.report_session != session
            or (
                offset > 0
                and (
                    item.timestamp - window[offset - 1].timestamp
                ).total_seconds()
                != 60
            )
            for offset, item in enumerate(window)
        ):
            continue
        starts[session].append(index)
        seen_dates[session].add(local_date)
    return starts


def _incident_results(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    candidates: dict[str, Any],
    model_cpu_values: list[float],
) -> tuple[dict[str, Any], dict[str, Any]]:
    all_starts = {
        duration: _event_starts(records, split, duration=duration)
        for duration in INCIDENT_DURATIONS
    }
    cpu_values = model_cpu_values
    report: dict[str, Any] = {}
    contamination: dict[str, Any] = {}

    for candidate_name, candidate in candidates.items():
        session_results: dict[str, Any] = {}
        injected_update_attempts = 0
        injected_update_accepts = 0
        adaptive_checkpoints: dict[int, AdaptiveStatisticalCandidate] = {}
        if candidate_name == "adaptive_statistical":
            unique_starts = sorted(
                {
                    start
                    for starts_by_session in all_starts.values()
                    for session_starts in starts_by_session.values()
                    for start in session_starts
                }
            )
            replay_state = candidate.clone()
            next_index = split["validation_end_index"]
            for start in unique_starts:
                for prefix_index in range(next_index, start):
                    prefix_cpu = records[prefix_index].cpu_pct
                    prefix_flag = replay_state.is_anomaly(prefix_cpu)
                    replay_state.update(prefix_cpu, flagged=prefix_flag)
                adaptive_checkpoints[start] = replay_state.clone()
                next_index = start
        for session in SESSION_CATEGORIES:
            session_results[session] = {}
            for magnitude in INCIDENT_MAGNITUDES:
                session_results[session][f"+{magnitude:g}"] = {}
                for duration in INCIDENT_DURATIONS:
                    flags: list[bool] = []
                    delays: list[int] = []
                    event_count = 0
                    for start in all_starts[duration][session]:
                        event_count += 1
                        simulated_cpu = list(cpu_values)
                        event_samples: list[bool] = []
                        actual_increases: list[float] = []
                        adaptive_state = (
                            adaptive_checkpoints[start].clone()
                            if candidate_name == "adaptive_statistical"
                            else None
                        )
                        state_before_injection = (
                            adaptive_state.baseline_summary()
                            if adaptive_state is not None
                            else None
                        )
                        for offset in range(duration):
                            index = start + offset
                            baseline_cpu = records[index].cpu_pct
                            incident_cpu = min(100.0, baseline_cpu + magnitude)
                            actual_increases.append(incident_cpu - baseline_cpu)
                            simulated_cpu[index] = incident_cpu
                            if candidate_name == "cpu_forecast":
                                features = feature_vector(
                                    records,
                                    simulated_cpu,
                                    index,
                                    candidate="forecast",
                                )
                                flagged = candidate.is_anomaly(
                                    features, incident_cpu
                                )
                            elif candidate_name == "isolation_forest":
                                features = feature_vector(
                                    records,
                                    simulated_cpu,
                                    index,
                                    candidate="isolation_forest",
                                )
                                flagged = candidate.is_anomaly(features)
                            else:
                                flagged = adaptive_state.is_anomaly(incident_cpu)
                                injected_update_attempts += 1
                                accepted = adaptive_state.update(
                                    incident_cpu,
                                    flagged=flagged,
                                    injected=True,
                                )
                                injected_update_accepts += int(accepted)
                            event_samples.append(flagged)
                        flags.extend(event_samples)
                        if any(event_samples):
                            delays.append(event_samples.index(True))
                        if adaptive_state is not None:
                            state_after_injection = (
                                adaptive_state.baseline_summary()
                            )
                            if state_after_injection != state_before_injection:
                                raise AssertionError(
                                    "Injected observations contaminated adaptive baseline."
                                )
                    sample_total = event_count * duration
                    detection_total = sum(flags)
                    session_results[session][f"+{magnitude:g}"][
                        f"{duration}_samples"
                    ] = {
                        "incidents": event_count,
                        "detected_incidents": len(delays),
                        "incident_detection_rate": (
                            len(delays) / event_count if event_count else None
                        ),
                        "incident_samples": sample_total,
                        "requested_cpu_increase_points": magnitude,
                        "mean_actual_cpu_increase_points": (
                            statistics.mean(actual_increases)
                            if actual_increases
                            else None
                        ),
                        "detected_samples": detection_total,
                        "sample_detection_rate": (
                            detection_total / sample_total if sample_total else None
                        ),
                        "mean_detection_delay_samples": (
                            statistics.mean(delays) if delays else None
                        ),
                        "mean_detection_delay_seconds": (
                            statistics.mean(delays) * 60 if delays else None
                        ),
                    }
        report[candidate_name] = session_results
        contamination[candidate_name] = (
            {
                "adaptive_updates": "none; fitted model is static during holdout",
                "injected_update_attempts": 0,
                "injected_update_accepts": 0,
            }
            if candidate_name != "adaptive_statistical"
            else {
                "adaptive_updates": (
                    "clean, unflagged CPU only; all injected samples explicitly "
                    "rejected, whether flagged or not"
                ),
                "injected_update_attempts": injected_update_attempts,
                "injected_update_accepts": injected_update_accepts,
                "injected_update_rejections": injected_update_attempts
                - injected_update_accepts,
                "event_baselines_unchanged_during_injection": True,
            }
        )
    return report, contamination


def _transition_results(
    records: list[TelemetryRecord],
    split: dict[str, Any],
    candidate_flags: dict[str, list[bool]],
) -> dict[str, Any]:
    start = split["validation_end_index"]
    grouped: dict[str, dict[str, Counter[str]]] = {
        name: defaultdict(Counter) for name in candidate_flags
    }
    for index in range(start + 1, len(records)):
        before = records[index - 1].report_session
        after = records[index].report_session
        if before == after:
            continue
        boundary_position = index - start
        transition = f"{before}->{after}"
        next_end = min(index + 61, len(records))
        if next_end - index < 61:
            continue
        for candidate_name, flags in candidate_flags.items():
            values = grouped[candidate_name][transition]
            values["boundaries"] += 1
            values["boundary_samples"] += 1
            values["boundary_false_positives"] += int(flags[boundary_position])
            values["subsequent_samples"] += 60
            values["subsequent_false_positives"] += sum(
                flags[boundary_position + 1 : boundary_position + 61]
            )
    return {
        candidate_name: {
            transition: {
                **dict(values),
                "boundary_false_positive_rate": (
                    values["boundary_false_positives"]
                    / values["boundary_samples"]
                    if values["boundary_samples"]
                    else None
                ),
                "subsequent_false_positive_rate": (
                    values["subsequent_false_positives"]
                    / values["subsequent_samples"]
                    if values["subsequent_samples"]
                    else None
                ),
            }
            for transition, values in candidate_transitions.items()
        }
        for candidate_name, candidate_transitions in grouped.items()
    }


def build_report(dataset_path: Path = DEFAULT_DATASET_PATH) -> dict[str, Any]:
    records, dataset_metadata = load_reference_records(dataset_path)
    split = chronological_split(records)
    candidates, validation, training_screen, model_cpu_values = _fit_candidates(
        records, split
    )
    normal_candidates = dict(candidates)
    normal_candidates["adaptive_statistical"] = candidates[
        "adaptive_statistical"
    ].clone()
    incident_candidates = dict(candidates)
    incident_candidates["adaptive_statistical"] = candidates[
        "adaptive_statistical"
    ].clone()
    normal, holdout_flags = _normal_holdout_results(
        records, split, normal_candidates, model_cpu_values
    )
    incidents, contamination = _incident_results(
        records, split, incident_candidates, model_cpu_values
    )
    adaptive_normal = normal_candidates["adaptive_statistical"]
    contamination["adaptive_statistical"].update(
        {
            "holdout_normal_accepted_updates": adaptive_normal.accepted_updates,
            "holdout_normal_rejected_flagged_updates": (
                adaptive_normal.rejected_flagged_updates
            ),
        }
    )
    transitions = _transition_results(records, split, holdout_flags)
    train_end = split["train_end_index"]
    validation_end = split["validation_end_index"]

    return {
        "report_version": REPORT_VERSION,
        "synthetic_only": True,
        "candidate_summary": {
            "cpu_forecast": (
                "HistGradientBoostingRegressor forecasts CPU from recent CPU "
                "lags/rolling statistics, RAM, log throughput, and cyclic "
                "time/day features; threshold is a validation 99th-percentile "
                "positive CPU residual."
            ),
            "isolation_forest": (
                "StandardScaler and IsolationForest score CPU, RAM, log "
                "throughput, CPU lags/changes, and cyclic time/day features; "
                "score threshold is the validation 99th percentile."
            ),
            "adaptive_statistical": (
                "One global rolling CPU median/MAD score; initializes from "
                "training CPU history, calibrates on validation residual scores, "
                "and updates only on unflagged, non-injected observations."
            ),
        },
        "protocol": {
            "source": dataset_metadata,
            "split_method": "chronological by Asia/Kolkata local calendar day",
            "split_fractions": {
                "training": TRAIN_DAY_FRACTION,
                "validation": VALIDATION_DAY_FRACTION,
                "holdout": 1 - TRAIN_DAY_FRACTION - VALIDATION_DAY_FRACTION,
            },
            "split": {
                **split,
                "training_samples": train_end,
                "validation_samples": validation_end - train_end,
                "holdout_samples": len(records) - validation_end,
                "training_session_counts": _session_counts(records[:train_end]),
                "validation_session_counts": _session_counts(
                    records[train_end:validation_end]
                ),
                "holdout_session_counts": _session_counts(records[validation_end:]),
            },
            "warmup_rows_excluded_from_scoring": MINIMUM_HISTORY,
            "target_validation_false_positive_rate": (
                TARGET_VALIDATION_FALSE_POSITIVE_RATE
            ),
            "incident_sessions": {
                duration: {
                    session: len(starts)
                    for session, starts in _event_starts(
                        records, split, duration=duration
                    ).items()
                }
                for duration in INCIDENT_DURATIONS
            },
            "incident_schedule": (
                "For each session and duration, choose the first eligible "
                "chronological holdout window per local date. Each incident is "
                "a CPU increase capped at 100%; other row context is unchanged."
            ),
            "training_suspected_sample_screen": training_screen,
            "holdout_used_for_model_or_threshold_selection": False,
            "session_specific_thresholds_or_rules": False,
            "injected_or_flagged_observations_used_for_training": False,
            "reference_csv_replay": True,
            "sample_interval_seconds": 60,
        },
        "validation_calibration": validation,
        "holdout_normal": normal,
        "holdout_incidents": incidents,
        "holdout_transition_false_positives": transitions,
        "baseline_contamination": contamination,
        "phase_2_4_context": {
            "established_normal_false_positives": 4,
            "established_normal_samples": 15000,
            "established_transition_false_positives": 0,
            "established_transition_samples": 3500,
            "note": (
                "Historical Phase 2.4 acceptance context only; it is not a "
                "same-data candidate comparison and was not modified."
            ),
        },
    }


def validate_report(report: dict[str, Any]) -> None:
    if report.get("report_version") != REPORT_VERSION:
        raise ValueError("Unexpected Phase 4.1 report version.")
    protocol = report["protocol"]
    if protocol["holdout_used_for_model_or_threshold_selection"]:
        raise ValueError("Holdout data cannot be used for model selection.")
    if protocol["injected_or_flagged_observations_used_for_training"]:
        raise ValueError("Injected or suspected samples cannot enter training.")
    if protocol["session_specific_thresholds_or_rules"]:
        raise ValueError("Session-specific candidate thresholds are prohibited.")
    if protocol["split"]["training_samples"] <= 0:
        raise ValueError("Training split must be non-empty.")
    if protocol["split"]["validation_samples"] <= 0:
        raise ValueError("Validation split must be non-empty.")
    if protocol["split"]["holdout_samples"] <= 0:
        raise ValueError("Holdout split must be non-empty.")
    if set(report["holdout_normal"]) != {
        "cpu_forecast",
        "isolation_forest",
        "adaptive_statistical",
    }:
        raise ValueError("All three candidates must have holdout normal results.")
    for candidate, sessions in report["holdout_normal"].items():
        if set(sessions) != set(SESSION_CATEGORIES):
            raise ValueError(f"{candidate} is missing a session category.")
        for session, metrics in sessions.items():
            if metrics["samples"] <= 0:
                raise ValueError(f"{candidate} has no {session} holdout samples.")
            if not 0 <= metrics["false_positives"] <= metrics["samples"]:
                raise ValueError(f"{candidate} has invalid {session} FP counts.")
    for candidate, details in report["baseline_contamination"].items():
        if details["injected_update_accepts"] != 0:
            raise ValueError(f"{candidate} accepted injected baseline updates.")


def write_report(report: dict[str, Any], output_path: Path) -> None:
    validate_report(report)
    with output_path.open("x", encoding="utf-8", newline="\n") as report_file:
        json.dump(report, report_file, indent=2, sort_keys=True)
        report_file.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT_PATH)
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"Refusing to overwrite existing report: {args.output}")
    report = build_report(args.dataset)
    write_report(report, args.output)
    print(
        json.dumps(
            {
                "report": str(args.output),
                "split": report["protocol"]["split"],
                "holdout_normal": report["holdout_normal"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
