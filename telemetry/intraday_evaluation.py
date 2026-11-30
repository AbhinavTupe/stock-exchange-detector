"""Locked-seed comparison for the evaluation-only intraday median experiment."""

from __future__ import annotations

import json
import statistics
from typing import Any

import telemetry.evaluation as evaluation
from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.intraday_experiment import (
    DEVELOPMENT_SEEDS,
    VALIDATION_SEEDS,
    IntradayMedians,
    build_intraday_medians,
    with_intraday_medians,
)


def _session_medians() -> IntradayMedians:
    return build_intraday_medians(
        evaluation.SESSIONS,
        end_time=evaluation.REFERENCE_END,
    )


def _candidate_report(
    seed: int,
    intraday_medians: IntradayMedians,
) -> dict[str, Any]:
    original_factory = evaluation._new_detector
    evaluation._new_detector = lambda: with_intraday_medians(
        original_factory(), intraday_medians
    )
    try:
        return evaluation.run_evaluation(seed)
    finally:
        evaluation._new_detector = original_factory


def _aggregate(
    reports: list[dict[str, Any]],
) -> dict[str, Any]:
    normal_samples = sum(row["normal"]["samples"] for row in reports)
    normal_false_positives = sum(
        row["normal"]["false_positives"] for row in reports
    )
    transition_samples = sum(
        row["transitions"]["normal_samples"] for row in reports
    )
    transition_false_positives = sum(
        row["transitions"]["false_positives"] for row in reports
    )
    incidents: dict[str, Any] = {}
    for magnitude in evaluation.ANOMALY_MAGNITUDES:
        for duration in evaluation.ANOMALY_DURATIONS:
            cases = [
                next(
                    case
                    for case in report["incidents"]
                    if case["requested_cpu_deviation_pct"] == magnitude
                    and case["duration_samples"] == duration
                )
                for report in reports
            ]
            incident_count = sum(case["injected_incidents"] for case in cases)
            detected_incidents = sum(
                case["detected_incidents"] for case in cases
            )
            sample_count = sum(
                case["incident_sample_count"] for case in cases
            )
            flagged_samples = sum(
                case["detected_anomalous_samples"] for case in cases
            )
            delays = [
                item["detection_delay_samples"]
                for case in cases
                for item in case["per_context"].values()
                if item["detection_delay_samples"] is not None
            ]
            incidents[f"+{magnitude:g}_x_{duration}"] = {
                "incidents": incident_count,
                "detected_incidents": detected_incidents,
                "incident_samples": sample_count,
                "detected_samples": flagged_samples,
                "mean_delay_samples": (
                    statistics.mean(delays) if delays else None
                ),
                "delay_denominator": len(delays),
                "per_context": {
                    context: {
                        "incidents": sum(
                            int(case["per_context"][context]["detected_incident"])
                            for case in cases
                        ),
                        "incident_count": len(cases),
                        "detected_samples": sum(
                            case["per_context"][context]["detected_samples"]
                            for case in cases
                        ),
                        "sample_count": len(cases) * duration,
                        "mean_delay_samples": (
                            statistics.mean(
                                [
                                    case["per_context"][context][
                                        "detection_delay_samples"
                                    ]
                                    for case in cases
                                    if case["per_context"][context][
                                        "detection_delay_samples"
                                    ]
                                    is not None
                                ]
                            )
                            if any(
                                case["per_context"][context][
                                    "detection_delay_samples"
                                ]
                                is not None
                                for case in cases
                            )
                            else None
                        ),
                    }
                    for context in evaluation.CONTEXT_ANCHORS
                },
            }
    return {
        "normal_samples": normal_samples,
        "normal_false_positives": normal_false_positives,
        "normal_false_positive_rate": (
            normal_false_positives / normal_samples
        ),
        "transition_samples": transition_samples,
        "transition_false_positives": transition_false_positives,
        "incidents": incidents,
    }


def run_experiment() -> dict[str, Any]:
    intraday_medians = _session_medians()
    per_seed = []
    for seed in VALIDATION_SEEDS:
        baseline = evaluation.run_evaluation(seed)
        candidate = _candidate_report(seed, intraday_medians)
        per_seed.append(
            {"seed": seed, "baseline": baseline, "candidate": candidate}
        )
    return {
        "synthetic_only": True,
        "development_seeds": DEVELOPMENT_SEEDS,
        "validation_seeds": VALIDATION_SEEDS,
        "configuration": {
            "reference_days": 56,
            "reference_step_minutes": 15,
            "reference_seed": 20261030,
            "opening_window_local": "09:15-10:00",
            "midday_window_local": "12:30-14:00",
            "closing_window_local": "14:30-15:30",
            "other_market_times": "shared weekday_market_session median",
            "market_mad_threshold": "unchanged Phase 2.4 detector threshold",
            "sustained_residual_window": 12,
            "sustained_residual_threshold_fraction": 0.60,
            "candidate_session_medians": intraday_medians,
        },
        "per_seed": per_seed,
        "aggregate": {
            name: _aggregate([row[name] for row in per_seed])
            for name in ("baseline", "candidate")
        },
    }


if __name__ == "__main__":
    print(json.dumps(run_experiment(), indent=2, sort_keys=True))
