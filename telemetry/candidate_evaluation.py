"""Locked holdout evaluation for the experimental Candidate A signal."""

from __future__ import annotations

import json
import statistics
from typing import Any

import telemetry.evaluation as evaluation
from telemetry.detector import CpuAnomalyDetector
from telemetry.experimental_signal import CandidateADetector, LOCKED_CUTOFF

DEVELOPMENT_SEEDS = (21027, 21028, 21029)
VALIDATION_SEEDS = (21032, 21033, 21034, 21035, 21036)


def _candidate_report(seed: int) -> dict[str, Any]:
    original_factory = evaluation._new_detector
    evaluation._new_detector = lambda: CandidateADetector(
        original_factory(), cutoff=LOCKED_CUTOFF
    )
    try:
        return evaluation.run_evaluation(seed)
    finally:
        evaluation._new_detector = original_factory


def run_validation() -> dict[str, Any]:
    per_seed = []
    for seed in VALIDATION_SEEDS:
        baseline = evaluation.run_evaluation(seed)
        candidate = _candidate_report(seed)
        per_seed.append(
            {
                "seed": seed,
                "baseline": baseline,
                "candidate": candidate,
            }
        )
    return {
        "synthetic_only": True,
        "cutoff": LOCKED_CUTOFF,
        "development_seeds": DEVELOPMENT_SEEDS,
        "validation_seeds": VALIDATION_SEEDS,
        "per_seed": per_seed,
        "aggregate": _aggregate(per_seed),
    }


def _aggregate(reports: list[dict[str, Any]]) -> dict[str, Any]:
    aggregate: dict[str, Any] = {}
    for variant in ("baseline", "candidate"):
        normal_samples = sum(
            row[variant]["normal"]["samples"] for row in reports
        )
        normal_false_positives = sum(
            row[variant]["normal"]["false_positives"] for row in reports
        )
        transitions = sum(
            row[variant]["transitions"]["normal_samples"] for row in reports
        )
        transition_false_positives = sum(
            row[variant]["transitions"]["false_positives"] for row in reports
        )
        incidents: dict[str, Any] = {}
        for magnitude in evaluation.ANOMALY_MAGNITUDES:
            for duration in evaluation.ANOMALY_DURATIONS:
                cases = [
                    next(
                        case
                        for case in row[variant]["incidents"]
                        if case["requested_cpu_deviation_pct"] == magnitude
                        and case["duration_samples"] == duration
                    )
                    for row in reports
                ]
                incident_count = sum(
                    case["injected_incidents"] for case in cases
                )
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
                    context["detection_delay_samples"]
                    for case in cases
                    for context in case["per_context"].values()
                    if context["detection_delay_samples"] is not None
                ]
                incidents[f"+{magnitude:g}_x_{duration}"] = {
                    "incidents": incident_count,
                    "detected_incidents": detected_incidents,
                    "incident_detection_rate": (
                        detected_incidents / incident_count
                    ),
                    "incident_samples": sample_count,
                    "flagged_samples": flagged_samples,
                    "sample_detection_rate": flagged_samples / sample_count,
                    "mean_delay_samples": (
                        statistics.mean(delays) if delays else None
                    ),
                    "delay_denominator_detected_incidents": len(delays),
                }
        gradual = {
            str(slope): [
                row[variant]["gradual_slopes"][str(slope)]
                for row in reports
            ]
            for slope in (0.1, 0.25, 0.5, 1.0)
        }
        aggregate[variant] = {
            "normal_samples": normal_samples,
            "normal_false_positives": normal_false_positives,
            "normal_false_positive_rate": (
                normal_false_positives / normal_samples
            ),
            "transition_samples": transitions,
            "transition_false_positives": transition_false_positives,
            "incidents": incidents,
            "gradual_slopes_per_seed": gradual,
        }
    return aggregate


if __name__ == "__main__":
    print(json.dumps(run_validation(), indent=2, sort_keys=True))
