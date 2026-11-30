import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telemetry.bucket_scoring import MetricScoringConfig, score_metric_bucket

REPORTS = Path(__file__).resolve().parents[1] / "reports"


def test_controlled_event_onsets_measure_elapsed_time_from_timestamps() -> None:
    bucket_start = datetime(2026, 11, 4, 3, 45, tzinfo=timezone.utc)
    bucket_end = bucket_start + timedelta(minutes=15)
    baseline = [50.0] * 7
    config = MetricScoringConfig("cpu", score_threshold=6.0, mad_scale_floor=1.0)
    expected = {
        0: (900.0, "HIGH_ANOMALY"),
        225: (675.0, "HIGH_ANOMALY"),
        450: (450.0, "HIGH_ANOMALY"),
        899: (None, "NORMAL"),
    }

    for onset_offset, (elapsed, status) in expected.items():
        event_start = bucket_start + timedelta(seconds=onset_offset)
        target = [50.0] * onset_offset + [90.0] * (900 - onset_offset)
        score = score_metric_bucket(
            target,
            baseline,
            readiness_state="BASELINE_READY",
            config=config,
        )

        assert score.status == status
        if elapsed is not None:
            assert (bucket_end - event_start).total_seconds() == elapsed


def test_duration_aware_report_preserves_all_direction_event_cases() -> None:
    report = json.loads(
        (REPORTS / "phase11_2_duration_aware_evaluation.json").read_text(
            encoding="utf-8"
        )
    )

    cohorts = report["aggregate_positive_event_cohorts"]
    assert cohorts["sub_15_minutes"] == {
        "event_count": 750,
        "true_positive": 375,
        "false_negative": 375,
    }
    assert cohorts["at_least_15_minutes"] == {
        "event_count": 3000,
        "true_positive": 2254,
        "false_negative": 746,
    }
    assert "spans_multiple_completed_buckets" not in cohorts
    assert len(report["cases"]) == 6
    assert all(
        case["by_duration"]["spans_multiple_completed_buckets"]["event_count"] == 0
        for case in report["cases"]
    )
    cpu_high = next(
        case
        for case in report["cases"]
        if case["metric"] == "cpu" and case["direction"] == "HIGH"
    )
    sub_15 = cpu_high["by_duration"]["sub_15_minutes"][
        "duration_cohort_confusion_with_shared_negatives"
    ]
    assert {
        key: sub_15[key]
        for key in (
            "true_positive",
            "false_positive",
            "true_negative",
            "false_negative",
        )
    } == {
        "true_positive": 125,
        "false_positive": 0,
        "true_negative": 1125,
        "false_negative": 125,
    }


def test_mild_shift_analysis_contains_every_below_threshold_case() -> None:
    report = json.loads(
        (REPORTS / "phase11_2_mild_shift_fn_analysis.json").read_text(
            encoding="utf-8"
        )
    )

    assert report["mild_shift_false_negative_count"] == 746
    assert len(report["cases"]) == 746
    assert all(case["event_duration_seconds"] == 900 for case in report["cases"])
    assert all(
        case["calculated_directional_score"] < case["configured_threshold"]
        for case in report["cases"]
    )
