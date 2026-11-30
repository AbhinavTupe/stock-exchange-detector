from dataclasses import replace
from datetime import datetime, timezone
import statistics

from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.evaluation import REFERENCE_END, SESSIONS
from telemetry.generator import generate_sample
from telemetry.session_variability_experiment import (
    VALIDATION_SEEDS,
    build_session_mads,
    select_session,
    with_session_variability,
)
from telemetry.session_variability_evaluation import run_seed_pair


SESSION_MADS = {
    "weekday_opening": 2.0,
    "weekday_midday": 4.0,
    "weekday_closing": 8.0,
}


def _sample(local_time: str):
    timestamp = datetime.fromisoformat(
        f"2026-10-26T{local_time}:00+05:30"
    )
    sample = generate_sample(timestamp, SESSIONS)
    return replace(
        sample,
        cpu_utilization_pct=50.0,
        workload_context={
            **sample.workload_context,
            "workload_profile": "weekday_market_session",
        },
    )


def test_session_selection_handles_opening_midday_and_closing() -> None:
    assert select_session(_sample("09:15")) == "weekday_opening"
    assert select_session(_sample("12:30")) == "weekday_midday"
    assert select_session(_sample("14:30")) == "weekday_closing"
    assert select_session(_sample("10:30")) is None


def test_expected_cpu_median_and_session_thresholds_follow_phase_baselines() -> None:
    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    detector = with_session_variability(
        CpuAnomalyDetector(baselines), SESSION_MADS
    )

    results = [
        detector.evaluate(_sample(local_time))
        for local_time in ("09:15", "12:30", "14:30")
    ]

    expected = [
        round(statistics.median(baselines[context]), 2)
        for context in (
            "weekday_market_opening",
            "weekday_market_midday",
            "weekday_market_closing",
        )
    ]
    assert [result.expected_cpu_pct for result in results] == expected
    assert [result.dynamic_threshold_pct for result in results] == [4.5, 9.0, 18.0]


def test_experiment_does_not_change_base_detector_behavior() -> None:
    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    sample = _sample("09:15")
    base_result = CpuAnomalyDetector(baselines).evaluate(sample)
    candidate = with_session_variability(
        CpuAnomalyDetector(baselines), SESSION_MADS
    )
    candidate_result = candidate.evaluate(sample)

    assert candidate_result.expected_cpu_pct == base_result.expected_cpu_pct
    assert candidate_result.dynamic_threshold_pct != base_result.dynamic_threshold_pct
    assert CpuAnomalyDetector(baselines).evaluate(sample) == base_result


def test_session_variability_reference_is_deterministic_and_reserved_seeds_fixed() -> None:
    first = build_session_mads(SESSIONS, end_time=REFERENCE_END)
    second = build_session_mads(SESSIONS, end_time=REFERENCE_END)

    assert first == second
    assert VALIDATION_SEEDS == (
        93047111,
        93047112,
        93047113,
        93047114,
        93047115,
    )
    assert all(value > 0 for value in first.values())


def test_paired_evaluation_is_reproducible_for_reserved_seed() -> None:
    mads = build_session_mads(SESSIONS, end_time=REFERENCE_END)

    assert run_seed_pair(VALIDATION_SEEDS[0], mads) == run_seed_pair(
        VALIDATION_SEEDS[0], mads
    )
