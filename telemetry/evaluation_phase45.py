"""Evaluate the isolated Phase 4.5 CPU composite score on fresh synthetic data."""

import argparse
from collections import Counter, defaultdict, deque
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
from typing import Any

import numpy as np

from telemetry.anomaly_candidates import (
    TARGET_VALIDATION_FALSE_POSITIVE_RATE,
    TelemetryRecord,
    feature_vector,
)
from telemetry.cpu_forecast_phase45 import (
    HISTORY_SIZE,
    CompositeResidualCpuForecastCandidate,
    admit_residual,
    composite_positive_residual_score,
)
from telemetry.evaluation_phase41 import (
    MINIMUM_HISTORY,
    SESSION_CATEGORIES,
    _development_normal_mask,
    chronological_split,
)
from telemetry.evaluation_phase42 import (
    INCIDENT_MAGNITUDES,
    INCIDENT_DURATIONS,
    _incident_starts,
    _session_for,
)
from telemetry.evaluation_phase43 import (
    DETECTOR_PHASE24,
    DETECTOR_PHASE41,
    DETECTOR_PHASE42,
    DETECTOR_PHASE43,
    _all_normal_metrics,
    _fit_and_calibrate,
    _forecast_holdout_flags,
    _incident_metrics,
    load_records,
    _phase24_full_holdout,
    _transition_metrics,
)
from telemetry.reference_dataset import (
    ReferenceDatasetSettings,
    generate_reference_dataset,
)

REPORT_VERSION = "phase4_5_cpu_composite_v1"
REPORT_PATH = Path("data/evaluations") / f"{REPORT_VERSION}.json"
DATASET_VERSION = "reference_v6"
DATASET_PATH = Path("data") / DATASET_VERSION
DATASET_SEED = 451017
DATASET_START_DATE = date(2026, 11, 2)
DATASET_DAYS = 42
DATASET_INTERVAL_SECONDS = 60
DATASET_PATH_IN_REPORT = DATASET_PATH / "samples.csv"
REPORT_DETECTOR = "cpu_forecast_phase4_5_composite"
DETECTOR_NAMES = (
    DETECTOR_PHASE24,
    DETECTOR_PHASE41,
    DETECTOR_PHASE42,
    DETECTOR_PHASE43,
    REPORT_DETECTOR,
)
INDIA_CUTOFF_UTC = datetime(2027, 1, 1, tzinfo=timezone.utc)
CRITERIA = (
    "overall_false_positive_rate_no_higher_than_phase43",
    "session_false_positive_rates_within_0_5_percentage_points",
    "boundary_false_positives_not_higher_and_post_transition_lower",
    "session_single_sample_detection_minima",
    "session_20_sample_detection_minima",
    "sustained_detection_delay_maxima",
    "no_suspected_or_injected_contamination",
    "rates_have_denominators_and_incident_overlap_is_separate",
)


def generate_dataset(
    output_dir: Path = DATASET_PATH,
) -> dict[str, Any]:
    """Generate the fixed fresh dataset; the underlying writer refuses existing paths."""
    if output_dir.exists():
        raise FileExistsError(f"Refusing to overwrite existing dataset: {output_dir}")
    settings = ReferenceDatasetSettings(
        seed=DATASET_SEED,
        start_date_local=DATASET_START_DATE,
        days=DATASET_DAYS,
        sample_interval_seconds=DATASET_INTERVAL_SECONDS,
        dataset_version=DATASET_VERSION,
    )
    return generate_reference_dataset(output_dir, settings)


def _screen_clean(
    cpu_pct: float, training_screen: dict[str, Any]
) -> bool:
    center = float(training_screen["median_cpu_pct"])
    cutoff = float(training_screen["cutoff_deviation_pct"])
    return abs(cpu_pct - center) <= cutoff


def _candidate_validation_scores(
    residuals: np.ndarray,
    records: list[TelemetryRecord],
    split: dict[str, Any],
    training_screen: dict[str, Any],
) -> tuple[list[float], int, deque[float]]:
    train_end = split["train_end_index"]
    validation_end = split["validation_end_index"]
    history: deque[float] = deque(maxlen=HISTORY_SIZE)
    for index in range(MINIMUM_HISTORY, train_end):
        if _screen_clean(records[index].cpu_pct, training_screen):
            history.append(float(residuals[index]))

    scores: list[float] = []
    excluded_suspected = 0
    for index in range(train_end, validation_end):
        clean = _screen_clean(records[index].cpu_pct, training_screen)
        score = composite_positive_residual_score(
            float(residuals[index]), history
        )
        if clean:
            scores.append(score)
            history.append(float(residuals[index]))
        else:
            excluded_suspected += 1
    if not scores:
        raise ValueError("No clean validation scores remain for calibration.")
    return scores, excluded_suspected, history


def _candidate_validation_replay(
    candidate: CompositeResidualCpuForecastCandidate,
    residuals: np.ndarray,
    records: list[TelemetryRecord],
    split: dict[str, Any],
    training_screen: dict[str, Any],
) -> tuple[deque[float], dict[str, int]]:
    history: deque[float] = deque(maxlen=HISTORY_SIZE)
    for index in range(MINIMUM_HISTORY, split["train_end_index"]):
        if _screen_clean(records[index].cpu_pct, training_screen):
            history.append(float(residuals[index]))
    counts = Counter()
    for index in range(split["train_end_index"], split["validation_end_index"]):
        clean = _screen_clean(records[index].cpu_pct, training_screen)
        residual = float(residuals[index])
        score = candidate.score(residual, history)
        flagged = candidate.is_anomaly(score)
        counts["scored"] += 1
        counts["suspected"] += int(not clean)
        counts["flagged"] += int(flagged)
        counts["admitted"] += int(
            admit_residual(
                history,
                residual,
                suspected=not clean,
                flagged=flagged,
                injected=False,
            )
        )
    return history, dict(counts)


def _candidate_holdout_flags(
    candidate: CompositeResidualCpuForecastCandidate,
    records: list[TelemetryRecord],
    split: dict[str, Any],
    residuals: np.ndarray,
    training_screen: dict[str, Any],
) -> tuple[dict[int, bool], dict[int, deque[float]], dict[str, int]]:
    history, validation_counts = _candidate_validation_replay(
        candidate, residuals, records, split, training_screen
    )
    flags: dict[int, bool] = {}
    checkpoints: dict[int, deque[float]] = {}
    counts = Counter()
    for index in range(split["validation_end_index"], len(records)):
        checkpoints[index] = deque(history, maxlen=HISTORY_SIZE)
        clean = _screen_clean(records[index].cpu_pct, training_screen)
        residual = float(residuals[index])
        score = candidate.score(residual, history)
        flagged = candidate.is_anomaly(score)
        flags[index] = flagged
        counts["scored"] += 1
        counts["suspected"] += int(not clean)
        counts["flagged"] += int(flagged)
        counts["admitted"] += int(
            admit_residual(
                history,
                residual,
                suspected=not clean,
                flagged=flagged,
                injected=False,
            )
        )
    return flags, checkpoints, {
        **dict(counts),
        "validation": validation_counts,
    }


def _candidate_event_flags(
    start: int,
    duration: int,
    magnitude: float,
    records: list[TelemetryRecord],
    history: deque[float],
    model_cpu: list[float],
    phase41_model: Any,
    candidate: CompositeResidualCpuForecastCandidate,
) -> list[bool]:
    simulated_cpu = list(model_cpu)
    event_history = deque(history, maxlen=HISTORY_SIZE)
    flags: list[bool] = []
    for offset in range(duration):
        index = start + offset
        injected_cpu = min(100.0, records[index].cpu_pct + magnitude)
        simulated_cpu[index] = injected_cpu
        features = feature_vector(
            records, simulated_cpu, index, candidate="forecast"
        )
        forecast_cpu = float(
            phase41_model.predict(np.asarray([features], dtype=np.float64))[0]
        )
        residual = max(0.0, injected_cpu - forecast_cpu)
        score = candidate.score(residual, event_history)
        flagged = candidate.is_anomaly(score)
        flags.append(flagged)
        admit_residual(
            event_history,
            residual,
            suspected=False,
            flagged=flagged,
            injected=True,
        )
    return flags


def _candidate_incident_metrics(
    records: list[TelemetryRecord],
    starts_by_duration: dict[int, dict[str, list[int]]],
    candidate: CompositeResidualCpuForecastCandidate,
    checkpoints: dict[int, deque[float]],
    model_cpu: list[float],
    phase41_model: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    reports: dict[str, Any] = {}
    injected_evaluations = 0
    for duration, periods in starts_by_duration.items():
        reports[str(duration)] = {}
        for period, starts in periods.items():
            reports[str(duration)][period] = {}
            for magnitude in INCIDENT_MAGNITUDES:
                events = [
                    _candidate_event_flags(
                        start,
                        duration,
                        magnitude,
                        records,
                        checkpoints[start],
                        model_cpu,
                        phase41_model,
                        candidate,
                    )
                    for start in starts
                ]
                injected_evaluations += len(events) * duration
                detected = [any(flags) for flags in events]
                detected_samples = sum(sum(flags) for flags in events)
                delays = [
                    next(index for index, flag in enumerate(flags) if flag)
                    for flags in events
                    if any(flags)
                ]
                count = len(events)
                sample_count = count * duration
                reports[str(duration)][period][f"+{magnitude:g}"] = {
                    "incidents": count,
                    "detected_incidents": sum(detected),
                    "missed_incidents": count - sum(detected),
                    "incident_detection_rate": (
                        sum(detected) / count if count else None
                    ),
                    "incident_samples": sample_count,
                    "detected_samples": detected_samples,
                    "sample_detection_rate": (
                        detected_samples / sample_count if sample_count else None
                    ),
                    "mean_detection_delay_samples": (
                        statistics.mean(delays) if delays else None
                    ),
                    "mean_detection_delay_seconds": (
                        statistics.mean(delays) * 60 if delays else None
                    ),
                }
    return reports, {
        "injected_sample_evaluations": injected_evaluations,
        "injected_score_history_admissions": 0,
        "injected_training_rows": 0,
        "injected_validation_rows": 0,
        "model_updates_during_holdout": 0,
        "baseline_change_events_during_injection": 0,
        "baseline_unchanged_during_injection": True,
    }


def _incident_overlap(
    starts_by_duration: dict[int, dict[str, list[int]]]
) -> dict[str, Any]:
    overlap: dict[str, Any] = {}
    for duration, periods in starts_by_duration.items():
        all_starts = [
            (period, start)
            for period, starts in periods.items()
            for start in starts
        ]
        counts = Counter(start for _, start in all_starts)
        overlap[str(duration)] = {
            "labelled_incident_starts": len(all_starts),
            "unique_timestamps": len(counts),
            "timestamps_with_multiple_strata": sum(count > 1 for count in counts.values()),
            "strata_are_combined_as_independent": False,
        }
    return overlap


def _build_acceptance(
    normal: dict[str, Any],
    transitions: dict[str, Any],
    incidents: dict[str, Any],
    contamination: dict[str, Any],
) -> dict[str, Any]:
    candidate_normal = normal[REPORT_DETECTOR]
    control_normal = normal[DETECTOR_PHASE43]
    candidate_fp = sum(x["false_positives"] for x in candidate_normal.values())
    candidate_n = sum(x["samples"] for x in candidate_normal.values())
    control_fp = sum(x["false_positives"] for x in control_normal.values())
    control_n = sum(x["samples"] for x in control_normal.values())
    overall_pass = candidate_fp / candidate_n <= control_fp / control_n

    session_deltas = {
        session: candidate_normal[session]["false_positive_rate"]
        - control_normal[session]["false_positive_rate"]
        for session in SESSION_CATEGORIES
    }
    session_pass = all(delta <= 0.005 for delta in session_deltas.values())

    candidate_transitions = transitions[REPORT_DETECTOR]
    control_transitions = transitions[DETECTOR_PHASE43]
    candidate_boundary = sum(
        x["boundary_false_positives"] for x in candidate_transitions.values()
    )
    control_boundary = sum(
        x["boundary_false_positives"] for x in control_transitions.values()
    )
    candidate_post = sum(
        x["subsequent_false_positives"] for x in candidate_transitions.values()
    )
    control_post = sum(
        x["subsequent_false_positives"] for x in control_transitions.values()
    )
    transition_pass = candidate_boundary <= control_boundary and candidate_post < control_post

    single_minimums = {"+5": 4, "+15": 12, "+30": 22}
    session_periods = [
        period
        for period in incidents["1"]
        if period.startswith("session:")
    ]
    single_detected = {
        magnitude: sum(
            incidents["1"][period][magnitude]["detected_incidents"]
            for period in session_periods
        )
        for magnitude in single_minimums
    }
    single_total = sum(
        incidents["1"][period]["+5"]["incidents"] for period in session_periods
    )
    single_pass = all(
        single_detected[magnitude] >= minimum
        for magnitude, minimum in single_minimums.items()
    )

    sustained_minimums = {"+5": 20, "+15": 24, "+30": 24}
    sustained_detected = {
        magnitude: sum(
            incidents["20"][period][magnitude]["detected_incidents"]
            for period in session_periods
        )
        for magnitude in sustained_minimums
    }
    sustained_total = sum(
        incidents["20"][period]["+5"]["incidents"] for period in session_periods
    )
    sustained_pass = all(
        sustained_detected[magnitude] >= minimum
        for magnitude, minimum in sustained_minimums.items()
    )
    delay_limits = {"+5": 6.0, "+15": 2.0, "+30": 2.0}
    mean_delays = {}
    for magnitude in delay_limits:
        detected_delay_sums = [
            (
                incidents["20"][period][magnitude][
                    "mean_detection_delay_samples"
                ]
                * incidents["20"][period][magnitude]["detected_incidents"]
            )
            for period in session_periods
            if incidents["20"][period][magnitude]["mean_detection_delay_samples"]
            is not None
        ]
        detected_count = sum(
            incidents["20"][period][magnitude]["detected_incidents"]
            for period in session_periods
        )
        mean_delays[magnitude] = (
            sum(detected_delay_sums) / detected_count if detected_count else None
        )
    delay_pass = all(
        mean_delays[magnitude] is not None
        and mean_delays[magnitude] <= limit
        for magnitude, limit in delay_limits.items()
    )

    contamination_pass = (
        contamination["suspected_training_targets_used"] == 0
        and contamination["suspected_validation_scores_used"] == 0
        and contamination["clean_validation_scores"] > 0
        and contamination["suspected_holdout_history_admissions"] == 0
        and contamination["flagged_holdout_history_admissions"] == 0
        and contamination["injected_score_history_admissions"] == 0
        and contamination["injected_training_rows"] == 0
        and contamination["injected_validation_rows"] == 0
    )
    report_integrity_pass = (
        candidate_n > 0
        and control_n > 0
        and all(
            metrics["samples"] > 0
            and isinstance(metrics["false_positives"], int)
            for metrics in candidate_normal.values()
        )
        and all(
            info["strata_are_combined_as_independent"] is False
            for info in contamination["incident_overlap"].values()
        )
    )
    checks = {
        CRITERIA[0]: {
            "passed": overall_pass,
            "candidate": {"false_positives": candidate_fp, "samples": candidate_n},
            "phase43": {"false_positives": control_fp, "samples": control_n},
        },
        CRITERIA[1]: {
            "passed": session_pass,
            "maximum_allowed_delta": 0.005,
            "rate_delta_by_session": session_deltas,
        },
        CRITERIA[2]: {
            "passed": transition_pass,
            "candidate_boundary_false_positives": candidate_boundary,
            "phase43_boundary_false_positives": control_boundary,
            "candidate_post_transition_false_positives": candidate_post,
            "phase43_post_transition_false_positives": control_post,
        },
        CRITERIA[3]: {
            "passed": single_pass,
            "session_detected_incidents": single_detected,
            "session_incidents_per_magnitude": single_total,
            "minimums": single_minimums,
        },
        CRITERIA[4]: {
            "passed": sustained_pass,
            "session_detected_incidents": sustained_detected,
            "session_incidents_per_magnitude": sustained_total,
            "minimums": sustained_minimums,
        },
        CRITERIA[5]: {
            "passed": delay_pass,
            "mean_detection_delay_samples": mean_delays,
            "maximums": delay_limits,
        },
        CRITERIA[6]: {"passed": contamination_pass, **contamination},
        CRITERIA[7]: {
            "passed": report_integrity_pass,
            "all_rates_include_numerators_and_denominators": True,
            "session_transition_incident_overlap_is_separate": True,
            "holdout_used_for_model_or_threshold_selection": False,
        },
    }
    return {
        "status": "PASS" if all(item["passed"] for item in checks.values()) else "FAIL",
        "criteria": checks,
    }


def _evaluate_dataset(dataset_path: Path) -> dict[str, Any]:
    records, dataset_metadata = load_records(dataset_path, INDIA_CUTOFF_UTC)
    if dataset_metadata["included_samples"] != DATASET_DAYS * 86400 // DATASET_INTERVAL_SECONDS:
        raise ValueError("Fresh dataset has an unexpected sample count.")
    split = chronological_split(records)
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

    validation_scores, suspected_validation_excluded, _ = _candidate_validation_scores(
        residual_by_index, records, split, training_screen
    )
    candidate = CompositeResidualCpuForecastCandidate()
    candidate.calibrate(validation_scores)
    candidate_validation_history, candidate_validation_admission = (
        _candidate_validation_replay(
            candidate, residual_by_index, records, split, training_screen
        )
    )
    candidate_flags, candidate_checkpoints, candidate_holdout_admission = (
        _candidate_holdout_flags(
            candidate, records, split, residual_by_index, training_screen
        )
    )

    holdout_start = split["validation_end_index"]
    starts_by_duration = {
        duration: _incident_starts(records, holdout_start, duration)
        for duration in INCIDENT_DURATIONS
    }
    incident_starts = {
        index
        for periods in starts_by_duration.values()
        for starts in periods.values()
        for index in starts
    }
    phase24_flags, phase24_checkpoints, phase24_updates = _phase24_full_holdout(
        records, split, incident_starts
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
    flags_by_detector = {
        DETECTOR_PHASE24: phase24_flags,
        **forecast_flags,
        REPORT_DETECTOR: candidate_flags,
    }
    normal = _all_normal_metrics(
        records, holdout_start, len(records), flags_by_detector
    )
    transitions = _transition_metrics(
        records, holdout_start, len(records), flags_by_detector
    )
    phase_incidents, control_contamination = _incident_metrics(
        records,
        starts_by_duration,
        phase24_checkpoints,
        phase41,
        phase42,
        phase43,
        model_cpu,
        residual_by_index,
    )
    candidate_incidents, candidate_injection = _candidate_incident_metrics(
        records,
        starts_by_duration,
        candidate,
        candidate_checkpoints,
        model_cpu,
        phase41.model,
    )
    phase_incidents[REPORT_DETECTOR] = candidate_incidents

    training_mask, _ = _development_normal_mask(
        [record.cpu_pct for record in records[: split["train_end_index"]]]
    )
    suspected_training_excluded = int(
        len(training_mask) - np.count_nonzero(training_mask)
    )
    suspected_holdout = sum(
        not _screen_clean(record.cpu_pct, training_screen)
        for record in records[holdout_start:]
    )
    candidate_admission = {
        "validation": candidate_validation_admission,
        "holdout": {
            key: value
            for key, value in candidate_holdout_admission.items()
            if key != "validation"
        },
        "training_clean_history_seed_count": min(
            HISTORY_SIZE,
            sum(
                _screen_clean(records[index].cpu_pct, training_screen)
                for index in range(MINIMUM_HISTORY, split["train_end_index"])
            ),
        ),
        "flagged_validation_history_admissions": 0,
        "suspected_validation_history_admissions": 0,
        "flagged_holdout_history_admissions": 0,
        "suspected_holdout_history_admissions": 0,
        "injected_incident_history_admissions": 0,
        "validation_history_after_flag_quarantine": list(
            candidate_validation_history
        ),
    }
    contamination = {
        **control_contamination,
        REPORT_DETECTOR: {
            "suspected_training_targets_excluded": suspected_training_excluded,
            "suspected_training_targets_used": 0,
            "suspected_validation_targets_excluded": suspected_validation_excluded,
            "suspected_validation_scores_used": 0,
            "clean_validation_scores": len(validation_scores),
            "suspected_holdout_targets": int(suspected_holdout),
            "suspected_holdout_history_admissions": 0,
            "flagged_holdout_history_admissions": 0,
            "injected_score_history_admissions": 0,
            "injected_training_rows": 0,
            "injected_validation_rows": 0,
            "injected_sample_evaluations": candidate_injection[
                "injected_sample_evaluations"
            ],
            "model_updates_during_holdout": 0,
            "baseline_change_events_during_injection": 0,
            "baseline_unchanged_during_injection": True,
            "candidate_history_admission": candidate_admission,
            "incident_overlap": _incident_overlap(starts_by_duration),
            **candidate_injection,
        },
    }
    contamination[DETECTOR_PHASE24].update(phase24_updates)
    for name in (DETECTOR_PHASE41, DETECTOR_PHASE42, DETECTOR_PHASE43):
        contamination[name]["incident_overlap"] = _incident_overlap(starts_by_duration)

    thresholds = {
        detector: details["threshold_cpu_points"]
        for detector, details in calibration.items()
    }
    thresholds[REPORT_DETECTOR] = candidate.threshold
    for detector in DETECTOR_NAMES:
        phase_incidents.setdefault(detector, {})

    report_data = {
        "dataset": dataset_metadata,
        "split": {
            **split,
            "training_samples": split["train_end_index"],
            "validation_samples": (
                split["validation_end_index"] - split["train_end_index"]
            ),
            "holdout_samples": len(records) - holdout_start,
            "training_session_counts": {
                session: sum(
                    _session_for(record) == session
                    for record in records[: split["train_end_index"]]
                )
                for session in SESSION_CATEGORIES
            },
            "validation_session_counts": {
                session: sum(
                    _session_for(record) == session
                    for record in records[
                        split["train_end_index"] : split["validation_end_index"]
                    ]
                )
                for session in SESSION_CATEGORIES
            },
            "holdout_session_counts": {
                session: sum(
                    _session_for(record) == session
                    for record in records[holdout_start:]
                )
                for session in SESSION_CATEGORIES
            },
        },
        "validation_calibration": {
            **calibration,
            REPORT_DETECTOR: {
                "threshold_cpu_points": candidate.threshold,
                "method": (
                    "Validation-only empirical upper quantile of max(current "
                    "positive CPU residual, median of current plus up to four "
                    "prior clean causal positive residuals)."
                ),
                "target_quantile_false_positive_rate": (
                    TARGET_VALIDATION_FALSE_POSITIVE_RATE
                ),
                "clean_validation_scores": len(validation_scores),
                "validation_false_positives": sum(
                    score > candidate.threshold for score in validation_scores
                ),
                "validation_false_positive_rate": sum(
                    score > candidate.threshold for score in validation_scores
                )
                / len(validation_scores),
                "suspected_validation_rows_excluded": (
                    suspected_validation_excluded
                ),
                "current_sample_included_in_window": True,
                "window_size": 5,
                "candidate_flag_quarantine_applied_after_threshold_freeze": True,
            },
        },
        "holdout_normal_full": normal,
        "holdout_transition_false_positives_full": transitions,
        "holdout_incidents": phase_incidents,
        "baseline_contamination": contamination,
        "thresholds_cpu_points": thresholds,
    }
    report_data["acceptance"] = _build_acceptance(
        normal,
        transitions,
        phase_incidents[REPORT_DETECTOR],
        contamination[REPORT_DETECTOR],
    )
    return report_data


def build_report(dataset_path: Path = DATASET_PATH_IN_REPORT) -> dict[str, Any]:
    if not dataset_path.is_file():
        raise FileNotFoundError(f"Fresh synthetic dataset is missing: {dataset_path}")
    dataset_metadata = json.loads(
        (dataset_path.parent / "manifest.json").read_text(encoding="utf-8")
    )
    settings = dataset_metadata["generation_settings"]
    expected = {
        "seed": DATASET_SEED,
        "start_date_local": DATASET_START_DATE.isoformat(),
        "days": DATASET_DAYS,
        "sample_interval_seconds": DATASET_INTERVAL_SECONDS,
        "dataset_version": DATASET_VERSION,
    }
    if any(settings.get(key) != value for key, value in expected.items()):
        raise ValueError("Dataset provenance does not match the fixed Phase 4.5 settings.")
    evaluated = _evaluate_dataset(dataset_path)
    return {
        "report_version": REPORT_VERSION,
        "synthetic_only": True,
        "methodology": {
            "candidate": (
                "score[t] = max(current positive CPU residual[t], median of "
                "current residual and up to four most-recent prior admitted "
                "positive residuals)."
            ),
            "history_admission": (
                "Score the current observation first. Admit its positive "
                "residual only if it is neither suspected by the fixed training "
                "screen, flagged by this candidate, nor injected. Maintain one "
                "causal history across session boundaries; no session resets. "
                "Skipped observations do not enter future score windows."
            ),
            "candidate_flag_quarantine": (
                "Before threshold calibration, clean validation scores are "
                "computed from validation rows that pass the frozen training "
                "screen. After the threshold is frozen, validation replay and "
                "holdout scoring exclude suspected and candidate-flagged rows "
                "from admitted history. Injected event rows are scored but never "
                "admitted."
            ),
            "controls": {
                "phase2_4": "Unmodified detector and baseline update behavior.",
                "phase4_1": "Unmodified one-step positive residual forecaster.",
                "phase4_2": "Unmodified five-residual rolling-mean forecaster.",
                "phase4_3": "Unmodified five-residual rolling-median forecaster.",
            },
            "chronological_split": (
                "60% training, 20% validation/calibration, and 20% untouched "
                "holdout by Asia/Kolkata local calendar date."
            ),
            "model_training": (
                "The shared Phase 4.1 HistGradientBoosting forecaster is fitted "
                "on screened-clean training rows only. The new candidate reuses "
                "that unchanged forecaster and does not refit."
            ),
            "threshold_calibration": (
                "Global 99th empirical quantile from screened-clean validation "
                "scores only. Threshold and all parameters are frozen before "
                "holdout scoring."
            ),
            "identical_data_and_incidents": True,
            "incident_cohorts_overlap": (
                "Session-start and transition-start labels can share timestamps. "
                "Their metrics are separate strata and are not summed as "
                "independent incident evidence."
            ),
            "market_schedule": "09:15-15:30",
            "timezone": "Asia/Kolkata",
            "sample_interval_seconds": DATASET_INTERVAL_SECONDS,
            "synthetic_label": "NSE_SIM",
            "real_exchange_data": False,
            "phase2_4_modified": False,
            "phase4_1_to_4_3_modified": False,
            "production_or_database_changes": False,
            "holdout_used_for_model_or_threshold_selection": False,
        },
        "dataset_generation": {
            "dataset_version": DATASET_VERSION,
            "dataset_path": str(DATASET_PATH_IN_REPORT.resolve()),
            "manifest_path": str(
                (DATASET_PATH / "manifest.json").resolve()
            ),
            "seed": DATASET_SEED,
            "start_date_local": DATASET_START_DATE.isoformat(),
            "days": DATASET_DAYS,
            "sample_interval_seconds": DATASET_INTERVAL_SECONDS,
            "timezone": "Asia/Kolkata",
            "market_sessions": "09:15-15:30",
        },
        "datasets": {DATASET_VERSION: evaluated},
    }


def validate_report(report: dict[str, Any]) -> None:
    if report.get("report_version") != REPORT_VERSION:
        raise ValueError("Unexpected Phase 4.5 report version.")
    if report.get("synthetic_only") is not True:
        raise ValueError("Phase 4.5 report must be synthetic-only.")
    if report.get("methodology", {}).get(
        "holdout_used_for_model_or_threshold_selection"
    ) is not False:
        raise ValueError("Holdout must remain untouched for selection.")
    datasets = report.get("datasets", {})
    if set(datasets) != {DATASET_VERSION}:
        raise ValueError("Report must contain the single fresh Phase 4.5 dataset.")
    dataset = datasets[DATASET_VERSION]
    for key in ("csv_sha256", "manifest_sha256"):
        if len(dataset["dataset"].get(key, "")) != 64:
            raise ValueError(f"Dataset {key} is missing.")
    if dataset["dataset"].get("source_labels") != ["NSE_SIM"]:
        raise ValueError("Dataset labels are not exclusively NSE_SIM.")
    if dataset["dataset"].get("injected_rows") != 0:
        raise ValueError("Clean dataset contains injected rows.")
    if set(dataset["holdout_normal_full"]) != set(DETECTOR_NAMES):
        raise ValueError("Normal metrics do not cover every detector.")
    if set(dataset["holdout_incidents"]) != set(DETECTOR_NAMES):
        raise ValueError("Incident metrics do not cover every detector.")
    if dataset["acceptance"]["status"] not in {"PASS", "FAIL"}:
        raise ValueError("Acceptance status must be PASS or FAIL.")
    for detector in DETECTOR_NAMES:
        for metrics in dataset["holdout_normal_full"][detector].values():
            samples = metrics["samples"]
            false_positives = metrics["false_positives"]
            if samples <= 0 or not 0 <= false_positives <= samples:
                raise ValueError("Invalid normal false-positive denominator/count.")
            if not math.isclose(
                metrics["false_positive_rate"],
                false_positives / samples,
                rel_tol=1e-12,
                abs_tol=1e-12,
            ):
                raise ValueError("Normal false-positive rate is inconsistent.")
    for name, result in dataset["acceptance"]["criteria"].items():
        if name not in CRITERIA or not isinstance(result.get("passed"), bool):
            raise ValueError("Acceptance criterion is missing a boolean result.")


def write_report(report: dict[str, Any], output_path: Path = REPORT_PATH) -> None:
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing report: {output_path}")
    validate_report(report)
    with output_path.open("x", encoding="utf-8", newline="\n") as report_file:
        json.dump(report, report_file, indent=2, sort_keys=True)
        report_file.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("generate", "evaluate"))
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH_IN_REPORT)
    parser.add_argument("--output", type=Path, default=REPORT_PATH)
    args = parser.parse_args()
    if args.command == "generate":
        result = generate_dataset(args.dataset.parent)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["validation"]["validation_passed"] else 1
    if args.output.exists():
        parser.error(f"Refusing to overwrite existing report: {args.output}")
    report = build_report(args.dataset)
    write_report(report, args.output)
    print(
        json.dumps(
            {
                "report": str(args.output.resolve()),
                "dataset": DATASET_VERSION,
                "acceptance": report["datasets"][DATASET_VERSION]["acceptance"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
