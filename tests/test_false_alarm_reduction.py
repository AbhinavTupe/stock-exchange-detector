from datetime import datetime, timedelta, timezone
import json
import urllib.request

import pytest

from telemetry.false_alarm_reduction import (
    PROTOCOL_PATH,
    DecisionPoint,
    _read_protocol,
    candidate_decisions,
    select_candidate,
    validate_splits,
)


def _points(
    values: list[tuple[float, int, float]],
    *,
    slot_indices: list[int] | None = None,
) -> list[DecisionPoint]:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    slots = slot_indices or [0] * len(values)
    return [
        DecisionPoint(
            timestamp=start + timedelta(seconds=index * 15),
            slot_index=slots[index],
            signed_score=score,
            longest_abnormal_run_seconds=run,
            target_window_mean=change,
            reference_window_median=0.0,
        )
        for index, (score, run, change) in enumerate(values)
    ]


def _base_trigger(change: float = 6.0) -> tuple[float, int, float]:
    return (4.5, 10, change)


def test_candidate_c0_fires_on_current_default_trigger() -> None:
    assert candidate_decisions([_points([_base_trigger()])[0]], "C0") == [True]
    assert candidate_decisions([_points([(4.5, 9, 6.0)])[0]], "C0") == [False]


def test_candidate_c1_requires_three_consecutive_decisions_over_30_seconds() -> None:
    points = _points([_base_trigger()] * 4)
    assert candidate_decisions(points, "C1") == [False, False, True, True]


def test_candidate_c2_requires_five_consecutive_decisions_over_60_seconds() -> None:
    points = _points([_base_trigger()] * 6)
    assert candidate_decisions(points, "C2") == [False, False, False, False, True, True]


def test_candidate_c3_stays_at_2_5_and_stops_below_threshold() -> None:
    points = _points(
        [
            _base_trigger(),
            (3.0, 0, 6.0),
            (2.49, 0, 6.0),
            _base_trigger(),
        ]
    )
    assert candidate_decisions(points, "C3") == [True, True, False, True]


def test_candidate_c4_requires_five_percentage_point_mean_change() -> None:
    points = _points([_base_trigger(4.99), _base_trigger(5.0)])
    assert candidate_decisions(points, "C4") == [False, True]


def test_candidate_c5_requires_ten_percentage_point_mean_change() -> None:
    points = _points([_base_trigger(9.99), _base_trigger(10.0)])
    assert candidate_decisions(points, "C5") == [False, True]


def test_candidate_c6_gates_before_30_second_persistence() -> None:
    points = _points(
        [
            _base_trigger(),
            _base_trigger(4.0),
            _base_trigger(),
            _base_trigger(),
            _base_trigger(),
        ]
    )
    assert candidate_decisions(points, "C6") == [False, False, False, False, True]


def test_candidate_c7_combines_hysteresis_guard_and_persistence() -> None:
    points = _points(
        [
            _base_trigger(),
            (3.0, 0, 6.0),
            (3.0, 0, 6.0),
            (3.0, 0, 4.0),
            (3.0, 0, 6.0),
            (3.0, 0, 6.0),
            (3.0, 0, 6.0),
        ]
    )
    assert candidate_decisions(points, "C7") == [
        False, False, True, False, False, False, True
    ]


def test_persistence_does_not_cross_pseudo_slot_boundary() -> None:
    points = _points(
        [_base_trigger()] * 4,
        slot_indices=[0, 0, 1, 1],
    )
    assert candidate_decisions(points, "C1") == [False, False, False, False]


def test_design_and_held_out_splits_are_disjoint_and_complete() -> None:
    protocol, _ = _read_protocol(PROTOCOL_PATH)
    validate_splits(protocol)
    overlapping = json.loads(json.dumps(protocol))
    overlapping["splits"]["held_out"].append(
        overlapping["splits"]["design"][0]
    )
    with pytest.raises(ValueError, match="disjoint"):
        validate_splits(overlapping)


def test_selection_uses_detection_eligibility_then_simplicity_tiebreak() -> None:
    candidate_metrics = {}
    for candidate_id in (f"C{index}" for index in range(8)):
        candidate_metrics[candidate_id] = {
            "pooled": {
                "detected_windows": 5,
                "false_alarm_minutes_per_hour": 1.0,
            }
        }
    candidate_metrics["C0"]["pooled"]["false_alarm_minutes_per_hour"] = 2.0
    candidate_metrics["C1"]["pooled"]["false_alarm_minutes_per_hour"] = 0.4
    candidate_metrics["C2"]["pooled"]["false_alarm_minutes_per_hour"] = 0.4
    candidate_metrics["C3"]["pooled"]["false_alarm_minutes_per_hour"] = 0.4
    candidate_metrics["C4"]["pooled"].update(
        detected_windows=4,
        false_alarm_minutes_per_hour=0.01,
    )
    assert select_candidate(candidate_metrics) == "C1"


def test_protocol_and_candidate_rules_need_no_network(monkeypatch) -> None:
    def reject_network(*args, **kwargs):
        raise AssertionError("Network access is not allowed in these tests.")

    monkeypatch.setattr(urllib.request, "urlopen", reject_network)
    protocol, _ = _read_protocol(PROTOCOL_PATH)
    assert protocol["source"]["commit"] == "ea702d75cc2258d9d7dd35ca8e5e2539d71f3140"
    assert candidate_decisions(_points([_base_trigger()] * 3), "C1") == [
        False,
        False,
        True,
    ]
