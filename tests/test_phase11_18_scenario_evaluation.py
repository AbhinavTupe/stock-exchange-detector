from datetime import date

import pytest

from telemetry.phase11_18_adaptive_evaluation import SyntheticBucket
from telemetry.phase11_18_detector import PHASE11_18_CONFIG, score_rolling_minutes
from telemetry.phase11_18_scenario_evaluation import (
    DEFAULT_PROTOCOL,
    LabelledEvent,
    ScenarioTarget,
    Setting,
    WindowFeature,
    _alarm,
    _build_features,
    _assign_cases,
    _eligible_windows,
    _read_protocol,
    _render_markdown,
    _scenario_catalog,
    _summarize_setting,
    _target_slots,
)
from telemetry.experimental_shadow import METRICS


def _target(case_id: str, scenario_type: str, events: list[LabelledEvent]) -> ScenarioTarget:
    bucket = SyntheticBucket(
        trading_date=date(2026, 11, 6),
        session_phase="opening",
        slot_start_local="09:45",
        load_factor=1.0,
        values={metric: [50.0] * 900 for metric in METRICS},
        labels={metric: [False] * 900 for metric in METRICS},
        intervals={},
        scenario=scenario_type,
        clean=not events,
    )
    return ScenarioTarget(
        case_id=case_id,
        bucket=bucket,
        scenario_type=scenario_type,
        level="mild" if events else None,
        events=events,
        references={metric: [[50.0] * 900 for _ in range(7)] for metric in METRICS},
        reference_dates=[date(2026, 4, 10)] * 7,
    )


def test_scenario_catalog_matches_registered_event_and_normal_counts() -> None:
    protocol, _ = _read_protocol(DEFAULT_PROTOCOL)
    catalog = _scenario_catalog(protocol)

    assert len(catalog) == 60
    assert sum(bool(case.directions) for case in catalog) == 50
    assert sum(len(case.directions) for case in catalog) == 60
    assert sum(not case.directions for case in catalog) == 10
    assert {case.strength_multiplier for case in catalog if case.level == "mild"} == {3.0}
    assert {case.strength_multiplier for case in catalog if case.level == "strong"} == {8.0}


def test_scenario_assignment_keeps_target_slots_in_time_order() -> None:
    protocol, _ = _read_protocol(DEFAULT_PROTOCOL)
    slots = _target_slots(date(2026, 4, 20), 10)

    assigned = _assign_cases(_scenario_catalog(protocol), slots, seed=2026120101)

    assert [slot for _, slot in assigned] == slots
    assert [slot[0] for _, slot in assigned] == sorted(slot[0] for slot in slots)


def test_live_windows_are_stride_aligned_and_do_not_reach_slot_boundary() -> None:
    bucket = _target("boundary", "normal_noise", []).bucket

    windows = _eligible_windows(bucket, window_seconds=30, stride_seconds=15)

    assert windows[0] == (1, 31)
    assert windows[-1] == (856, 886)
    assert len(windows) == 58
    assert all((end - 1) % 15 == 0 and end <= 886 for _, end in windows)


def test_current_setting_decisions_match_existing_detector_for_full_slot() -> None:
    references = [
        [40.0 + index * 0.02 + reference_index * 0.3 for index in range(900)]
        for reference_index in range(7)
    ]
    target = [
        value + (8.0 if 300 <= index < 390 else 0.0)
        for index, value in enumerate(references[3])
    ]
    setting = Setting(threshold=4.0, window_seconds=60, persistence_seconds=10)

    features = _build_features(
        [
            ScenarioTarget(
                case_id="parity",
                bucket=SyntheticBucket(
                    trading_date=date(2026, 11, 6),
                    session_phase="opening",
                    slot_start_local="09:45",
                    load_factor=1.0,
                    values={metric: target for metric in METRICS},
                    labels={metric: [False] * 900 for metric in METRICS},
                    intervals={},
                    scenario="parity",
                ),
                scenario_type="parity",
                level=None,
                events=[],
                references={metric: references for metric in METRICS},
                reference_dates=[date(2026, 4, 10)] * 7,
            )
        ],
        {
            "grid": {
                "stride_seconds": PHASE11_18_CONFIG.cadence_seconds,
                "window_seconds": [60],
            }
        },
    )
    actual = features[("parity", "cpu", 60)]

    assert len(actual) == 56
    for feature in actual:
        start = feature.start_offset_seconds
        end = feature.evaluation_offset_seconds + 1
        existing = score_rolling_minutes(
            target[start:end],
            [reference[start:end] for reference in references],
            threshold=setting.threshold,
            scale_floor=PHASE11_18_CONFIG.scale_floors["cpu"],
        )[0]
        assert feature.score == pytest.approx(existing["score"])
        assert feature.direction == existing["direction"]
        assert feature.longest_abnormal_run_seconds == (
            existing["longest_abnormal_run_seconds"]
        )
        assert _alarm(feature, setting) == (existing["status"] != "NORMAL")


def test_event_matching_and_false_alarm_episodes_are_metric_specific() -> None:
    event = LabelledEvent(
        event_id="cpu-event",
        metric="cpu",
        scenario_type="spike",
        level="mild",
        direction="high",
        start_offset_seconds=30,
        end_offset_seconds=60,
    )
    target = _target("injected", "spike", [event])
    features = {
        ("injected", "cpu", 60): [
            WindowFeature(0, 45, 5.0, "HIGH", 10),
            WindowFeature(240, 300, 5.0, "HIGH", 10),
            WindowFeature(345, 405, 5.0, "HIGH", 10),
            WindowFeature(540, 600, 5.0, "HIGH", 10),
        ],
        ("injected", "ram", 60): [
            WindowFeature(240, 300, 5.0, "HIGH", 10),
            WindowFeature(345, 405, 5.0, "HIGH", 10),
        ],
        ("injected", "tps", 60): [],
    }

    result = _summarize_setting([target], features, Setting(4.0, 60, 10))

    assert result["tp_events"] == 1
    assert result["fn_events"] == 0
    assert result["false_alarm_episodes"] == 3
    rows = {
        (row["scenario_type"], row["metric"]): row
        for row in result["by_scenario_type_and_metric"]
    }
    assert rows[("spike", "cpu")]["tp"] == 1
    assert rows[("spike", "cpu")]["fp_episodes"] == 2
    assert rows[("spike", "ram")]["event_count"] == 0
    assert rows[("spike", "ram")]["fp_episodes"] == 1
    assert result["normal_case_results"] == []


def test_normal_case_alarms_are_reported_and_empty_data_is_zeroed() -> None:
    normal_target = _target("normal", "normal_noise", [])
    features = {
        ("normal", "cpu", 60): [WindowFeature(0, 60, 5.0, "HIGH", 10)],
        ("normal", "ram", 60): [],
        ("normal", "tps", 60): [],
    }
    normal_result = _summarize_setting(
        [normal_target],
        features,
        Setting(4.0, 60, 10),
    )
    empty_result = _summarize_setting([], {}, Setting(4.0, 60, 10))

    assert normal_result["tp_events"] == 0
    assert normal_result["false_alarm_episodes"] == 1
    assert normal_result["normal_case_results"][0]["scenario_type"] == "normal_noise"
    assert empty_result["tp_events"] == 0
    assert empty_result["fn_events"] == 0
    assert empty_result["false_alarm_episodes"] == 0
    assert empty_result["eligible_metric_hours"] == 0
    assert empty_result["false_alarms_per_hour"] == 0


def test_markdown_report_includes_validation_ranking_and_test_normal_cases() -> None:
    metrics = {
        "tp_events": 1,
        "fn_events": 0,
        "false_alarm_episodes": 0,
        "precision": 1.0,
        "recall": 1.0,
        "f1": 1.0,
        "false_alarms_per_hour": 0.0,
    }
    setting = {"threshold": 4.0, "window_seconds": 60, "persistence_seconds": 10}
    row = {
        "setting": setting,
        **metrics,
        "mean_detection_delay_seconds": 15.0,
    }
    report = {
        "protocol_id": "test",
        "selected_setting": setting,
        "current_setting": setting,
        "validation": {
            "selection": {
                "top_five": [row],
                "current_setting_metrics": row,
            }
        },
        "test_results": {
            run: {
                "metrics": metrics,
                "by_scenario_type_and_metric": [],
                "normal_case_results": [
                    {
                        "scenario_type": "normal_noise",
                        "metric": "cpu",
                        "fp_episodes": 1,
                        "false_alarms_per_hour": 2.0,
                    }
                ],
                "missed_events": [],
            }
            for run in ("selected", "current")
        },
        "limitations": ["Synthetic scenarios only."],
    }

    markdown = _render_markdown(report)

    assert "## Validation ranking" in markdown
    assert "## Test normal cases" in markdown
    assert "normal_noise | cpu | 1 | 2.000" in markdown
