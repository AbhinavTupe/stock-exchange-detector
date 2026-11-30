from datetime import date

from telemetry.evaluation_bucket_scoring import (
    BASELINE_DAYS,
    SCENARIOS,
    SESSION_SLOTS,
    _make_records,
    _run_multi_metric_evaluation,
    _previous_trading_dates,
)
from telemetry.market_calendar_2026 import (
    PENDING_SPECIAL_SESSION_DATES,
    WEEKDAY_HOLIDAYS,
    WEEKEND_HOLIDAYS,
)


def test_evaluation_covers_all_25_market_slots_by_session() -> None:
    assert {
        session: len(slots) for session, slots in SESSION_SLOTS.items()
    } == {
        "opening": 3,
        "active_trading": 18,
        "closing": 4,
    }
    assert sum(map(len, SESSION_SLOTS.values())) == 25
    assert len(
        {
            slot
            for slots in SESSION_SLOTS.values()
            for slot in slots
        }
    ) == 25


def test_evaluation_uses_prior_trading_days_and_excludes_invalid_baseline_buckets() -> None:
    target = date(2026, 12, 1)
    trading_dates = _previous_trading_dates(target, 28)
    assert len(trading_dates) == 28
    assert all(day < target and day.weekday() < 5 for day in trading_dates)
    assert not any(day in WEEKDAY_HOLIDAYS for day in trading_dates)
    assert not any(day in WEEKEND_HOLIDAYS for day in trading_dates)
    assert not any(day in PENDING_SPECIAL_SESSION_DATES for day in trading_dates)

    records, exclusions = _make_records(range(1, 2))
    expected_baseline_dates = [
        day.isoformat() for day in trading_dates[4:11]
    ]
    assert len(records) == 25 * len(SCENARIOS)
    assert all(record["baseline_valid_bucket_count"] == BASELINE_DAYS for record in records)
    assert all(record["baseline_candidate_days_searched"] == 14 for record in records)
    assert all(record["baseline_dates"] == expected_baseline_dates for record in records)
    assert exclusions == {
        "injected": 25,
        "incomplete": 25,
        "contaminated": 25,
        "confirmed_anomalous": 25,
    }


def test_evaluation_labels_include_small_moderate_large_and_short_events() -> None:
    labels = {
        name: (magnitude, duration, anomalous)
        for name, magnitude, duration, anomalous in SCENARIOS
    }
    assert labels["small_shift_3pp"] == (3.0, 900, False)
    assert labels["moderate_shift_8pp"] == (8.0, 900, True)
    assert labels["large_shift_18pp"] == (18.0, 900, True)
    assert labels["sustained_shift_18pp_480s"] == (18.0, 480, True)
    assert labels["short_spike_45pp_5s"] == (45.0, 5, False)


def test_multi_metric_evaluation_tunes_independently_and_reports_holdout() -> None:
    report = _run_multi_metric_evaluation()

    assert report["tuning"]["seed_range"] == [1, 5]
    assert report["holdout"]["seed_range"] == [1001, 1005]
    assert report["holdout"]["scenario_distribution_differs_from_tuning"] is True
    for metric in ("cpu", "ram", "tps"):
        result = report["metrics"][metric]
        assert result["configuration"]["selected_from_tuning"] is True
        assert result["holdout_case_count"] == 1750
        assert set(result["holdout_by_session"]) == {
            "opening",
            "active_trading",
            "closing",
        }
        assert result["holdout"]["direction_accuracy"] == 1.0
        assert result["holdout"]["false_positive_rate"] is not None
        assert result["holdout"]["mean_detection_delay_seconds"] == 900.0
        assert {
            "normal",
            "natural_workload_change",
            "mild_high_holdout",
            "moderate_high_holdout",
            "severe_high_holdout",
            "mild_low_holdout",
            "moderate_low_holdout",
            "severe_low_holdout",
            "short_high_30s",
        }.issubset(result["holdout_by_scenario"])
        for direction in ("HIGH", "LOW"):
            direction_result = result["direction_results"][direction]
            assert set(direction_result["holdout_by_session"]) == {
                "opening",
                "active_trading",
                "closing",
            }
            assert sum(
                direction_result["holdout"][key]
                for key in (
                    "true_positive",
                    "false_positive",
                    "true_negative",
                    "false_negative",
                )
            ) == result["holdout_case_count"]
            for session_result in direction_result["holdout_by_session"].values():
                assert sum(
                    session_result[key]
                    for key in (
                        "true_positive",
                        "false_positive",
                        "true_negative",
                        "false_negative",
                    )
                ) > 0

    assert report["cross_metric_independence_predictions"] == {
        "cpu_only_low": {
            "cpu": "LOW_ANOMALY",
            "ram": "NORMAL",
            "tps": "NORMAL",
        },
        "ram_only_high": {
            "cpu": "NORMAL",
            "ram": "HIGH_ANOMALY",
            "tps": "NORMAL",
        },
        "tps_only_low": {
            "cpu": "NORMAL",
            "ram": "NORMAL",
            "tps": "LOW_ANOMALY",
        },
        "multiple_metrics_low": {
            "cpu": "LOW_ANOMALY",
            "ram": "LOW_ANOMALY",
            "tps": "LOW_ANOMALY",
        },
    }
    assert {
        result["decision"]
        for result in report["short_lived_event_results"].values()
    } == {"NORMAL"}
    assert report["false_negative_count"] == len(report["false_negatives"])
    assert report["false_negative_count"] == sum(
        report["metrics"][metric]["direction_results"][direction]["holdout"][
            "false_negative"
        ]
        for metric in ("cpu", "ram", "tps")
        for direction in ("HIGH", "LOW")
    )
    assert all(
        row["actual_decision"] != row["expected_decision"]
        and row["historical_median"] is not None
        and row["historical_mad"] is not None
        and row["scale"] > 0
        and row["selected_threshold"] > 0
        and row["likely_cause"]
        for row in report["false_negatives"]
    )
    assert report["holdout_independence_assessment"]["seed_ranges_disjoint"]
    assert report["holdout_independence_assessment"]["scenario_parameters_differ"]
