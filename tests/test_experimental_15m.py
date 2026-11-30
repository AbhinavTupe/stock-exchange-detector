from datetime import date, timedelta

import pytest

from telemetry.experimental_15m_v1 import (
    build_metric_reference,
    combined_detection,
    score_bucket_evidence,
    within_bucket_detection,
)
from telemetry.evaluation_experimental_15m import (
    _calibrate_thresholds,
    _select_candidate_method,
)
from telemetry.evaluation_phase11_10 import (
    HistoricalBucket,
    select_official_history,
)


def _cpu_reference(value: float = 50.0):
    return build_metric_reference("cpu", [[value] * 900 for _ in range(7)])


def test_reference_requires_seven_complete_buckets() -> None:
    with pytest.raises(ValueError, match="seven"):
        build_metric_reference("cpu", [[50.0] * 900 for _ in range(6)])


def test_scan_detects_sustained_high_and_low_directions() -> None:
    reference = _cpu_reference()
    high = [50.0] * 900
    high[:60] = [70.0] * 60
    low = [50.0] * 900
    low[:60] = [30.0] * 60

    high_evidence = score_bucket_evidence("cpu", high, reference)
    low_evidence = score_bucket_evidence("cpu", low, reference)

    assert high_evidence.direction == "HIGH"
    assert low_evidence.direction == "LOW"
    assert high_evidence.scan_score > 0
    assert low_evidence.scan_score > 0
    assert high_evidence.longest_abnormal_run_seconds == 60
    assert low_evidence.longest_abnormal_run_seconds == 60


def test_scan_ranks_sustained_shift_above_isolated_spike() -> None:
    reference = _cpu_reference()
    sustained = [50.0] * 900
    sustained[:60] = [70.0] * 60
    isolated = [50.0] * 900
    isolated[30] = 100.0

    sustained_evidence = score_bucket_evidence("cpu", sustained, reference)
    isolated_evidence = score_bucket_evidence("cpu", isolated, reference)

    assert sustained_evidence.scan_score > isolated_evidence.scan_score
    assert sustained_evidence.abnormal_sample_count > (
        isolated_evidence.abnormal_sample_count
    )


def test_detection_uses_calibrated_threshold_and_preserves_direction() -> None:
    evidence = score_bucket_evidence(
        "cpu",
        [70.0] * 60 + [50.0] * 840,
        _cpu_reference(),
    )

    detected = within_bucket_detection(evidence, threshold=evidence.scan_score)
    below_threshold = within_bucket_detection(
        evidence, threshold=evidence.scan_score + 0.01
    )

    assert detected.status == "HIGH_ANOMALY"
    assert detected.direction == "HIGH"
    assert below_threshold.status == "NORMAL"


def test_optional_persistence_guard_rejects_short_run_without_changing_default() -> None:
    cpu_values = [50.0] * 900
    cpu_values[30] = 100.0
    evidence = {
        "cpu": score_bucket_evidence(
            "cpu", cpu_values, _cpu_reference()
        ),
        "ram": score_bucket_evidence(
            "ram",
            [50.0] * 900,
            build_metric_reference("ram", [[50.0] * 900 for _ in range(7)]),
        ),
        "tps": score_bucket_evidence(
            "tps",
            [500.0] * 900,
            build_metric_reference("tps", [[500.0] * 900 for _ in range(7)]),
        ),
    }
    threshold = evidence["cpu"].scan_score

    unchanged = combined_detection(
        "cpu", evidence, threshold=threshold
    )
    guarded = combined_detection(
        "cpu",
        evidence,
        threshold=threshold,
        minimum_abnormal_run_seconds=2,
    )

    assert unchanged.status == "HIGH_ANOMALY"
    assert guarded.status == "NORMAL"
    assert evidence["cpu"].longest_abnormal_run_seconds == 1


def test_calibration_threshold_exceeds_all_normal_scores() -> None:
    normal_scores = [
        {
            "within_bucket_evidence": {
                ("cpu", "opening"): [1.0, 3.0],
            },
            "multi_signal_only": {
                ("cpu", "opening"): [2.0, 4.0],
            },
            "combined_experimental": {
                ("cpu", "opening"): [3.0, 5.0],
            },
        }
    ]

    thresholds, report = _calibrate_thresholds(normal_scores)

    for method, expected_maximum in (
        ("within_bucket_evidence", 3.0),
        ("multi_signal_only", 4.0),
        ("combined_experimental", 5.0),
    ):
        threshold = thresholds[method][("cpu", "opening")]
        assert threshold > expected_maximum
        assert (
            report[method]["cpu:opening"]["maximum_calibration_normal_score"]
            == expected_maximum
        )


def test_development_selection_excludes_candidates_that_break_gates() -> None:
    results = {
        "within_bucket_evidence": {
            "normal_control_false_positives": 0,
            "normal_control_session_transition_false_positives": 0,
            "median_detection_delay_min": 15,
            "incident_recall": 0.81,
        },
        "multi_signal_only": {
            "normal_control_false_positives": 1,
            "normal_control_session_transition_false_positives": 0,
            "median_detection_delay_min": 5,
            "incident_recall": 0.99,
        },
        "combined_experimental": {
            "normal_control_false_positives": 0,
            "normal_control_session_transition_false_positives": 1,
            "median_detection_delay_min": 5,
            "incident_recall": 0.90,
        },
    }

    assert _select_candidate_method(results) == "within_bucket_evidence"


def test_official_history_eligibility_falls_back_to_fourteen_days() -> None:
    target_date = date(2026, 2, 2)
    calendar = [
        date(2026, 1, 5) + timedelta(days=index)
        for index in range(28)
        if (date(2026, 1, 5) + timedelta(days=index)).weekday() < 5
    ]
    target = HistoricalBucket(
        data_origin="historical_synthetic",
        trading_date=target_date,
        session="opening",
        slot_start_local="09:15",
        metric="cpu",
        median=50.0,
    )
    latest = calendar[-7:]
    candidates = [
        HistoricalBucket(
            data_origin="historical_synthetic",
            trading_date=day,
            session="opening",
            slot_start_local="09:15",
            metric="cpu",
            median=40.0 + index,
            prior_metric_anomaly=index in (5, 6),
        )
        for index, day in enumerate(latest)
    ]
    candidates.extend(
        HistoricalBucket(
            data_origin="historical_synthetic",
            trading_date=day,
            session="opening",
            slot_start_local="09:15",
            metric="cpu",
            median=45.0 + index,
        )
        for index, day in enumerate(calendar[-14:-7])
    )
    candidates.extend(
        [
            HistoricalBucket(
                data_origin="historical_synthetic",
                trading_date=calendar[-1],
                session="opening",
                slot_start_local="09:15",
                metric="cpu",
                median=50.0,
                injected_sample_count=1,
            ),
            HistoricalBucket(
                data_origin="historical_synthetic",
                trading_date=calendar[-2],
                session="opening",
                slot_start_local="09:15",
                metric="cpu",
                median=50.0,
                coverage_pct=89.9,
            ),
        ]
    )

    selected, searched = select_official_history(
        target=target,
        metric="cpu",
        candidates=candidates,
        calendar_dates=calendar,
    )

    assert searched == 14
    assert len(selected) == 7
    assert selected == sorted(selected, key=lambda row: row.trading_date, reverse=True)
    assert all(not row.prior_metric_anomaly for row in selected)
    assert all(row.injected_sample_count == 0 for row in selected)


def test_official_history_rejects_ineligible_target() -> None:
    target = HistoricalBucket(
        data_origin="historical_synthetic",
        trading_date=date(2026, 2, 2),
        session="opening",
        slot_start_local="09:15",
        metric="cpu",
        median=50.0,
        coverage_pct=89.0,
    )

    selected, searched = select_official_history(
        target=target,
        metric="cpu",
        candidates=[],
        calendar_dates=[],
    )

    assert selected == []
    assert searched == 0


@pytest.mark.parametrize(
    ("metric", "values"),
    [
        ("cpu", [101.0] * 900),
        ("ram", [-1.0] * 900),
        ("tps", [1.5] * 900),
        ("cpu", [50.0] * 899),
    ],
)
def test_invalid_series_is_rejected(metric: str, values: list[float]) -> None:
    reference_value = 500.0 if metric == "tps" else 50.0
    reference = build_metric_reference(
        metric, [[reference_value] * 900 for _ in range(7)]
    )
    with pytest.raises(ValueError):
        score_bucket_evidence(metric, values, reference)
