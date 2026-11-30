"""Paired five-seed evaluation of the isolated session-variability candidate."""

from __future__ import annotations

import json
import statistics
from typing import Any

import telemetry.evaluation as evaluation
from telemetry.detector import CpuAnomalyDetector
from telemetry.session_variability_experiment import (
    DEVELOPMENT_SEEDS,
    REFERENCE_DAYS,
    REFERENCE_STEP_MINUTES,
    REFERENCE_SEED,
    SESSION_WINDOWS,
    VALIDATION_SEEDS,
    SessionVariability,
    build_session_mads,
    with_session_variability,
)


def _session_mads() -> SessionVariability:
    return build_session_mads(
        evaluation.SESSIONS,
        end_time=evaluation.REFERENCE_END,
    )


def _candidate_report(
    seed: int,
    session_mads: SessionVariability,
) -> dict[str, Any]:
    original_factory = evaluation._new_detector
    evaluation._new_detector = lambda: with_session_variability(
        original_factory(), session_mads
    )
    try:
        return evaluation.run_evaluation(seed)
    finally:
        evaluation._new_detector = original_factory


def run_seed_pair(
    seed: int,
    session_mads: SessionVariability,
) -> dict[str, Any]:
    if seed not in VALIDATION_SEEDS:
        raise ValueError("Evaluation seed must be in the reserved validation set.")
    return {
        "seed": seed,
        "baseline": evaluation.run_evaluation(seed),
        "candidate": _candidate_report(seed, session_mads),
    }


def _aggregate(reports: list[dict[str, Any]]) -> dict[str, Any]:
    normal_samples = sum(report["normal"]["samples"] for report in reports)
    normal_false_positives = sum(
        report["normal"]["false_positives"] for report in reports
    )
    normal_by_context = {
        context: {
            "samples": sum(
                report["normal"]["per_context"][context]["samples"]
                for report in reports
            ),
            "false_positives": sum(
                report["normal"]["per_context"][context]["false_positives"]
                for report in reports
            ),
        }
        for context in evaluation.CONTEXT_ANCHORS
    }
    transition_samples = sum(
        report["transitions"]["normal_samples"] for report in reports
    )
    transition_false_positives = sum(
        report["transitions"]["false_positives"] for report in reports
    )
    transition_by_context = {
        context: sum(
            report["transitions"]["false_alerts_by_context"].get(context, 0)
            for report in reports
        )
        for context in evaluation.CONTEXT_ANCHORS
    }
    incidents: dict[str, Any] = {}
    for magnitude in evaluation.ANOMALY_MAGNITUDES:
        per_seed_cases = [
            next(
                case
                for case in report["incidents"]
                if case["requested_cpu_deviation_pct"] == magnitude
                and case["duration_samples"] == 20
            )
            for report in reports
        ]
        delay_values = [
            context["detection_delay_samples"]
            for case in per_seed_cases
            for context in case["per_context"].values()
            if context["detection_delay_samples"] is not None
        ]
        incidents[f"+{magnitude:g}"] = {
            "detected_incidents": sum(
                case["detected_incidents"] for case in per_seed_cases
            ),
            "incidents": sum(
                case["injected_incidents"] for case in per_seed_cases
            ),
            "detected_samples": sum(
                case["detected_anomalous_samples"] for case in per_seed_cases
            ),
            "incident_samples": sum(
                case["incident_sample_count"] for case in per_seed_cases
            ),
            "mean_delay_samples": (
                statistics.mean(delay_values) if delay_values else None
            ),
            "delay_denominator": len(delay_values),
            "per_context": {
                context_name: {
                    "detected_incidents": sum(
                        int(case["per_context"][context_name]["detected_incident"])
                        for case in per_seed_cases
                    ),
                    "incidents": len(per_seed_cases),
                    "detected_samples": sum(
                        case["per_context"][context_name]["detected_samples"]
                        for case in per_seed_cases
                    ),
                    "samples": len(per_seed_cases) * 20,
                }
                for context_name in evaluation.CONTEXT_ANCHORS
            },
            "per_seed": [
                {
                    "seed": report["seed"],
                    "incidents": case["detected_incidents"],
                    "incident_count": case["injected_incidents"],
                    "samples": case["detected_anomalous_samples"],
                    "sample_count": case["incident_sample_count"],
                    "mean_delay_samples": case["mean_detection_delay_samples"],
                }
                for report, case in zip(reports, per_seed_cases)
            ],
        }
    return {
        "normal_samples": normal_samples,
        "normal_false_positives": normal_false_positives,
        "normal_by_context": normal_by_context,
        "transition_samples": transition_samples,
        "transition_false_positives": transition_false_positives,
        "transition_false_positives_by_context": transition_by_context,
        "incidents": incidents,
    }


def run_experiment() -> dict[str, Any]:
    session_mads = _session_mads()
    per_seed = []
    for seed in VALIDATION_SEEDS:
        per_seed.append(run_seed_pair(seed, session_mads))
    return {
        "synthetic_only": True,
        "development_seeds": DEVELOPMENT_SEEDS,
        "validation_seeds": VALIDATION_SEEDS,
        "configuration": {
            "reference_days": REFERENCE_DAYS,
            "reference_step_minutes": REFERENCE_STEP_MINUTES,
            "reference_seed": REFERENCE_SEED,
            "shared_expected_cpu_median": True,
            "session_specific_mads": session_mads,
            "session_thresholds": {
                name: max(
                    evaluation.MAD_THRESHOLD_MULTIPLIER * mad,
                    evaluation.MINIMUM_THRESHOLD_PCT,
                )
                for name, mad in session_mads.items()
            },
            "windows_local": {
                name: f"{start:%H:%M}-{end:%H:%M}"
                for name, (start, end) in SESSION_WINDOWS.items()
            },
        },
        "per_seed": per_seed,
        "aggregate": {
            name: _aggregate([row[name] for row in per_seed])
            for name in ("baseline", "candidate")
        },
    }


if __name__ == "__main__":
    print(json.dumps(run_experiment(), indent=2, sort_keys=True))
