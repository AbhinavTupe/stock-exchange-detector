from datetime import date

import pytest

from telemetry.phase11_18_adaptive_evaluation import (
    GAIN_CANDIDATES,
    SCENARIOS,
    SESSION_SLOTS,
    _dataset_coverage,
    _evaluate_mode,
    generate_development_history,
    generate_later_test_set,
    tune_development,
    write_adaptive_decisions_csv,
)


def test_development_generator_covers_sessions_slots_weekdays_and_load_changes() -> None:
    history, development = generate_development_history()
    history_coverage = _dataset_coverage(history)
    development_coverage = _dataset_coverage(development)

    assert history[-1].trading_date < development[0].trading_date
    assert set(history_coverage["weekday_dates"]) == {
        "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"
    }
    assert all(value > 0 for value in history_coverage["weekday_dates"].values())
    assert len(history_coverage["sessions"]) == 3
    assert len(history_coverage["session_slot_buckets"]) == len(SESSION_SLOTS)
    assert len(development_coverage["session_slot_buckets"]) == len(SESSION_SLOTS)
    assert set(development_coverage["scenario_buckets"]) == {
        scenario[0] for scenario in SCENARIOS
    }
    assert development_coverage["load_factor_max"] > development_coverage["load_factor_min"]
    assert any(not bucket.clean for bucket in history)


def test_reference_selection_is_past_only_weekday_matched_with_explicit_fallback() -> None:
    from telemetry.phase11_18_adaptive_evaluation import _select_references

    history, development = generate_development_history()
    target = development[0]
    weekday = _select_references(history, target, weekday_matching=True)

    assert weekday["ready"] is True
    assert weekday["fallback"] is None
    assert len(weekday["reference_dates"]) == 7
    assert all(
        date.fromisoformat(reference_date) < target.trading_date
        and date.fromisoformat(reference_date).weekday() == target.trading_date.weekday()
        for reference_date in weekday["reference_dates"]
    )

    too_few_weekdays = [
        item for item in history
        if item.trading_date.weekday() == target.trading_date.weekday()
        and item.session_phase == target.session_phase
        and item.slot_start_local == target.slot_start_local
    ][:3]
    fallback = _select_references(too_few_weekdays, target, weekday_matching=True)
    assert fallback["fallback"] == "current_matching"
    assert fallback["ready"] is False
    assert len(fallback["reference_dates"]) == 3
    assert all(
        date.fromisoformat(reference_date) < target.trading_date
        for reference_date in fallback["reference_dates"]
    )


def test_adaptive_evaluation_persists_per_decision_metadata(tmp_path) -> None:
    history, development = generate_development_history()
    result = _evaluate_mode(
        history,
        development[:1],
        "combined",
        gain=0.25,
        include_decision_rows=True,
    )
    output = write_adaptive_decisions_csv(
        {"test_results": {"combined": result}},
        tmp_path / "decisions.csv",
    )
    assert output.is_file()
    assert len(result["decision_rows"]) == 3 * 57
    row = result["decision_rows"][0]
    assert row["mode"] == "combined"
    assert row["config_version"].endswith("phase11.18-adaptive-v1")
    assert len(row["reference_dates"]) == 7
    assert "expected_before_adjustment" in row
    assert "expected_after_adjustment" in row
    assert "fallback=" in row["explanation"]
    with pytest.raises(FileExistsError):
        write_adaptive_decisions_csv(
            {"test_results": {"combined": result}},
            output,
        )


def test_development_tuning_uses_only_development_samples() -> None:
    protocol = tune_development()
    assert protocol.history[-1].trading_date < protocol.development[0].trading_date
    assert protocol.report["development_tuning"]["gain_candidates"] == list(GAIN_CANDIDATES)
    assert protocol.selected_gain in GAIN_CANDIDATES
    assert protocol.report["workload_trace"]["workload_decisions"] > 0


def test_later_test_generator_rejects_overlap_with_development() -> None:
    with pytest.raises(ValueError, match="after the development"):
        generate_later_test_set(
            seed=211130,
            test_start=date(2025, 4, 25),
            development_end=date(2025, 4, 25),
        )
