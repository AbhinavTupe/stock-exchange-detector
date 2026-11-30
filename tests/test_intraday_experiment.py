from dataclasses import replace
from datetime import datetime, timezone
import statistics

from telemetry.config import parse_market_sessions
from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.evaluation import REFERENCE_END, SESSIONS
from telemetry.generator import generate_sample
from telemetry.intraday_experiment import (
    build_intraday_medians,
    select_intraday_profile,
    with_intraday_medians,
)


INTRADAY_MEDIANS = {
    "weekday_opening": 60.0,
    "weekday_midday": 55.0,
    "weekday_closing": 45.0,
}


def _sample(local_time: str, *, profile: str = "weekday_market_session"):
    timestamp = datetime.fromisoformat(f"2026-10-26T{local_time}:00+05:30")
    sample = generate_sample(timestamp, SESSIONS)
    return replace(
        sample,
        cpu_utilization_pct=50.0,
        workload_context={
            **sample.workload_context,
            "workload_profile": profile,
        },
    )


def test_intraday_profile_selection_uses_fixed_session_windows() -> None:
    assert select_intraday_profile(_sample("09:15")) == "weekday_opening"
    assert select_intraday_profile(_sample("09:59")) == "weekday_opening"
    assert select_intraday_profile(_sample("12:30")) == "weekday_midday"
    assert select_intraday_profile(_sample("13:59")) == "weekday_midday"
    assert select_intraday_profile(_sample("14:30")) == "weekday_closing"
    assert select_intraday_profile(_sample("15:29")) == "weekday_closing"


def test_intraday_selection_falls_back_outside_windows_and_profiles() -> None:
    assert select_intraday_profile(_sample("10:30")) is None
    assert select_intraday_profile(_sample("14:15")) is None
    assert select_intraday_profile(_sample("10:30", profile="weekend")) is None


def test_intraday_median_candidate_uses_shared_expected_value_on_fallback() -> None:
    base = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    candidate = with_intraday_medians(
        CpuAnomalyDetector(base), INTRADAY_MEDIANS
    )
    sample = _sample("10:30")

    result = candidate.evaluate(sample)

    assert result.expected_cpu_pct == round(
        statistics.median(base["weekday_market_midday"]), 2
    )


def test_intraday_median_changes_expected_cpu_not_shared_threshold() -> None:
    base = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    baseline_detector = CpuAnomalyDetector(base)
    candidate_detector = with_intraday_medians(
        CpuAnomalyDetector(base), INTRADAY_MEDIANS
    )
    sample = _sample("09:15")

    baseline_result = baseline_detector.evaluate(sample)
    candidate_result = candidate_detector.evaluate(sample)

    assert candidate_result.expected_cpu_pct == 60.0
    assert (
        candidate_result.dynamic_threshold_pct
        == baseline_result.dynamic_threshold_pct
    )


def test_intraday_candidate_resets_residual_window_on_context_transition() -> None:
    detector = with_intraday_medians(
        CpuAnomalyDetector(
            build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
        ),
        INTRADAY_MEDIANS,
    )
    opening = _sample("09:15")
    detector.evaluate(opening)
    assert len(detector._suspect_residuals["weekday_opening"]) == 1

    midday = _sample("12:30")
    detector.evaluate(midday)

    assert "weekday_opening" not in detector._suspect_residuals
    assert len(detector._suspect_residuals["weekday_midday"]) == 1


def test_historical_intraday_reference_has_all_session_medians() -> None:
    sessions = parse_market_sessions("09:15-11:30,12:30-15:30")
    medians = build_intraday_medians(sessions, end_time=REFERENCE_END)

    assert set(medians) == {
        "weekday_opening",
        "weekday_midday",
        "weekday_closing",
    }
    assert all(30 <= value <= 70 for value in medians.values())
