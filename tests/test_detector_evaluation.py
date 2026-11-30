import pytest

from telemetry.evaluation import run_evaluation, run_multi_seed_evaluation


@pytest.fixture(scope="module")
def report():
    return run_evaluation()


def test_deterministic_evaluation_reports_normal_target_failure(report) -> None:
    assert report["normal"]["samples"] == 3000
    assert report["normal"]["false_positive_rate"] == pytest.approx(
        281 / 3000
    )
    assert report["normal"]["false_positive_rate"] > 0.05
    assert report["transitions"]["maximum_consecutive_false_alerts"] == 2
    severe_sustained = next(
        case
        for case in report["incidents"]
        if case["requested_cpu_deviation_pct"] == 30
        and case["duration_samples"] == 20
    )
    assert severe_sustained["sample_detection_rate"] >= 0.95
    assert severe_sustained["detected_incidents"] == severe_sustained[
        "injected_incidents"
    ]


def test_modest_deviation_is_not_automatically_classified_as_anomalous(report) -> None:
    modest = [
        case
        for case in report["incidents"]
        if case["requested_cpu_deviation_pct"] == 5
    ]
    one_sample = next(case for case in modest if case["duration_samples"] == 1)
    sustained = next(case for case in modest if case["duration_samples"] == 20)
    assert one_sample["detected_anomalous_samples"] == 0
    assert sustained["detected_anomalous_samples"] == 63


def test_sustained_detection_reports_sample_and_incident_denominators(report) -> None:
    sustained_moderate = next(
        case
        for case in report["incidents"]
        if case["requested_cpu_deviation_pct"] == 15
        and case["duration_samples"] == 20
    )
    assert sustained_moderate["injected_incidents"] == 6
    assert sustained_moderate["detected_incidents"] == 6
    assert sustained_moderate["incident_sample_count"] == 120
    assert sustained_moderate["detected_anomalous_samples"] == 119
    assert sustained_moderate["mean_detection_delay_samples"] == pytest.approx(
        1 / 6
    )
    assert sustained_moderate["mean_detection_delay_seconds"] == pytest.approx(
        1 / 6
    )
    assert sustained_moderate["grouped_alerts"] == 6
    assert sustained_moderate["suppressed_repeat_alerts"] == 113

    sustained_severe = next(
        case
        for case in report["incidents"]
        if case["requested_cpu_deviation_pct"] == 30
        and case["duration_samples"] == 20
    )
    assert sustained_severe["injected_incidents"] == 6
    assert sustained_severe["detected_incidents"] == 6
    assert sustained_severe["incident_sample_count"] == 120
    assert sustained_severe["detected_anomalous_samples"] == 120
    assert sustained_severe["duplicate_alerts"] == 114
    assert sustained_severe["grouped_alerts"] == 6
    assert sustained_severe["suppressed_repeat_alerts"] == 114
    assert sustained_severe["mean_detection_delay_samples"] == 0


def test_multiple_fixed_seeds_preserve_reported_normal_and_incident_metrics() -> None:
    report = run_multi_seed_evaluation()

    assert report["seeds"] == (21027, 21028, 21029, 21030, 21031)
    assert report["normal"]["samples"] == 15000
    assert report["normal"]["false_positives"] == 1415
    assert report["normal"]["false_positive_rate"] == pytest.approx(
        1415 / 15000
    )
    assert all(
        context["false_positives"] > 0
        for context in report["normal"]["per_context"].values()
    )
    assert all(
        seed_report["transitions"]["false_positives"] >= 33
        for seed_report in report["per_seed"]
    )
    sustained_moderate_sample_hits = 0
    sustained_moderate_delay_total = 0.0
    sustained_moderate_grouped_alerts = 0
    for seed_report in report["per_seed"]:
        sustained_moderate = next(
            case
            for case in seed_report["incidents"]
            if case["requested_cpu_deviation_pct"] == 15
            and case["duration_samples"] == 20
        )
        sustained_moderate_sample_hits += sustained_moderate[
            "detected_anomalous_samples"
        ]
        sustained_moderate_delay_total += (
            sustained_moderate["mean_detection_delay_samples"]
        )
        sustained_moderate_grouped_alerts += sustained_moderate["grouped_alerts"]
    assert sustained_moderate_sample_hits == 599
    assert sustained_moderate_grouped_alerts == 30
    assert sustained_moderate_delay_total / len(report["per_seed"]) == pytest.approx(
        1 / 30
    )
    for seed_report in report["per_seed"]:
        sustained_moderate = next(
            case
            for case in seed_report["incidents"]
            if case["requested_cpu_deviation_pct"] == 15
            and case["duration_samples"] == 20
        )
        assert sustained_moderate["detected_incidents"] == 6
        assert sustained_moderate["mean_detection_delay_seconds"] < 5.5


def test_separate_market_session_profiles_have_enough_reference_and_are_measured(
    report,
) -> None:
    comparison = report["market_profile_comparison"]

    assert comparison["reference_period_days"] == 56
    assert {
        profile: values["reference_samples"]
        for profile, values in comparison["separate_profiles"].items()
    } == {
        "weekday_opening": 111,
        "weekday_midday": 666,
        "weekday_closing": 148,
    }
    assert comparison["normal_false_positives"] == {
        "weekday_opening": 168,
        "weekday_midday": 8,
        "weekday_closing": 31,
    }
    assert comparison["normal_samples"] == {
        "weekday_opening": 500,
        "weekday_midday": 500,
        "weekday_closing": 500,
    }
    assert comparison["incident_detection"]["+15_x_1"][
        "incident_detection_rate"
    ] == pytest.approx(2 / 3)
    assert comparison["incident_detection"]["+15_x_20"][
        "incident_detection_rate"
    ] == 1
    assert comparison["incident_detection"]["+15_x_20"][
        "sample_detection_rate"
    ] == pytest.approx(59 / 60)


def test_gradual_change_detection_delay_and_baseline_shift_are_reported(report) -> None:
    gradual = report["gradual_change"]

    assert gradual["samples"] == 60
    assert gradual["injected"] is False
    assert gradual["first_detection_delay_samples"] == 14
    assert gradual["first_detection_delay_seconds"] == 14
    assert gradual["flagged_samples"] == 46
    assert gradual["baseline_shift_pct"] == 0


def test_gradual_slope_results_capture_detection_and_adaptation_tradeoff(report) -> None:
    slopes = report["gradual_slopes"]

    assert slopes["0.1"]["first_detection_delay_samples"] == 49
    assert slopes["0.1"]["baseline_shift_pct"] == 0
    assert slopes["0.25"]["first_detection_delay_samples"] == 23
    assert slopes["0.25"]["baseline_shift_pct"] < 1
    assert slopes["0.5"]["first_detection_delay_samples"] == 14
    assert slopes["0.5"]["baseline_shift_pct"] == 0
    assert slopes["1.0"]["first_detection_delay_samples"] == 7
    assert slopes["1.0"]["baseline_shift_pct"] == 0
