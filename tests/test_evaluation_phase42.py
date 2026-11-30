from datetime import datetime, timedelta, timezone

import pytest

from telemetry.anomaly_candidates import TelemetryRecord
from telemetry.evaluation_phase42 import (
    DETECTOR_NAMES,
    REPORT_VERSION,
    SESSION_CATEGORIES,
    _causal_training_values,
    _incident_starts,
    _normal_scoring_indices,
    _transition_metrics,
    chronological_split,
    validate_report,
    write_report,
)


def _record(timestamp: datetime, phase: str, profile: str) -> TelemetryRecord:
    return TelemetryRecord(
        timestamp=timestamp,
        cpu_pct=40.0,
        ram_pct=50.0,
        throughput_tps=100,
        session_phase=phase,
        workload_profile=profile,
    )


def _valid_report() -> dict:
    return {
        "report_version": REPORT_VERSION,
        "synthetic_only": True,
        "methodology": {
            "phase2_4_detector_modified": False,
            "phase4_1_forecaster_modified": False,
            "holdout_used_for_model_or_threshold_selection": False,
            "new_synthetic_holdout_independent": True,
            "real_exchange_data": False,
        },
        "datasets": {
            "reference_v3": {
                "dataset": {
                    "source_labels": ["NSE_SIM"],
                    "injected_rows": 0,
                },
                "split": {
                    "training_samples": 1,
                    "validation_samples": 1,
                    "holdout_samples": 1,
                },
                "holdout_normal": {
                    detector: {
                        session: {
                            "samples": 1,
                            "false_positives": 0,
                        }
                        for session in SESSION_CATEGORIES
                    }
                    for detector in DETECTOR_NAMES
                },
                "baseline_contamination": {
                    detector: {"injected_update_accepts": 0}
                    for detector in DETECTOR_NAMES
                },
                "holdout_incidents": {
                    detector: {"1": {}, "20": {}}
                    for detector in DETECTOR_NAMES
                },
            }
        },
    }


def test_training_screen_replaces_suspected_values_with_prior_history() -> None:
    start = datetime(2026, 8, 17, tzinfo=timezone.utc)
    records = [
        TelemetryRecord(
            timestamp=start + timedelta(minutes=index),
            cpu_pct=40.0 + index % 5,
            ram_pct=50.0,
            throughput_tps=100,
            session_phase="weekday_off_session",
            workload_profile="weekday_off_session",
        )
        for index in range(160)
    ]
    records[80] = TelemetryRecord(
        timestamp=records[80].timestamp,
        cpu_pct=99.0,
        ram_pct=50.0,
        throughput_tps=100,
        session_phase="weekday_off_session",
        workload_profile="weekday_off_session",
    )

    model_cpu, mask, screen = _causal_training_values(records, 150)

    assert not mask[80]
    assert model_cpu[80] == 42.0
    assert screen["causal_replacements"] == 1
    assert "no later training observation" in screen["replacement_rule"]


def test_chronological_split_keeps_local_calendar_dates_disjoint() -> None:
    start = datetime(2026, 8, 17, tzinfo=timezone.utc)
    records = [
        _record(
            start + timedelta(days=index),
            "weekday_off_session",
            "weekday_off_session",
        )
        for index in range(10)
    ]

    split = chronological_split(records)

    assert split["train_end_local_date_exclusive"] == "2026-08-23"
    assert split["validation_end_local_date_exclusive"] == "2026-08-25"
    assert split["train_end_index"] == 6
    assert split["validation_end_index"] == 8


def test_incident_schedule_covers_sessions_and_exact_transitions() -> None:
    start = datetime(2026, 8, 17, 9, 14, tzinfo=timezone.utc)
    records = [
        _record(start, "weekday_off_session", "weekday_off_session"),
        _record(start + timedelta(minutes=1), "opening", "weekday_market_session"),
        _record(start + timedelta(minutes=2), "opening", "weekday_market_session"),
        _record(start + timedelta(minutes=3), "midday", "weekday_market_session"),
        _record(start + timedelta(minutes=4), "midday", "weekday_market_session"),
        _record(start + timedelta(minutes=5), "closing", "weekday_market_session"),
        _record(start + timedelta(minutes=6), "closing", "weekday_market_session"),
        _record(start + timedelta(minutes=7), "weekday_off_session", "weekday_off_session"),
    ]

    starts = _incident_starts(records, 0, 1)

    assert starts["session:opening"] == [1]
    assert starts["session:midday"] == [3]
    assert starts["session:closing"] == [5]
    assert starts["transition:weekday_off_session->opening"] == [1]
    assert starts["transition:opening->midday"] == [3]
    assert starts["transition:midday->closing"] == [5]


def test_normal_windows_include_transition_boundary_and_following_samples() -> None:
    start = datetime(2026, 8, 17, tzinfo=timezone.utc)
    phases = (
        ["weekday_off_session"] * 10
        + ["opening"] * 30
        + ["midday"] * 30
        + ["closing"] * 20
        + ["weekday_off_session"] * 20
    )
    records = [
        _record(
            start + timedelta(minutes=index),
            phase,
            "weekday_market_session"
            if phase in {"opening", "midday", "closing"}
            else "weekday_off_session",
        )
        for index, phase in enumerate(phases)
    ]

    selected = set(_normal_scoring_indices(records, 0))
    flags = {
        "detector": {
            index: index == 10 or index == 15
            for index in selected
        }
    }

    transitions = _transition_metrics(records, 0, flags)["detector"]

    opening = transitions["weekday_off_session->opening"]
    assert opening["boundaries"] == 1
    assert opening["boundary_samples"] == 1
    assert opening["boundary_false_positives"] == 1
    assert opening["subsequent_samples"] == 10
    assert opening["subsequent_false_positives"] == 1


def test_report_validation_rejects_holdout_tuning_and_missing_labels() -> None:
    report = _valid_report()
    validate_report(report)

    report["methodology"]["holdout_used_for_model_or_threshold_selection"] = True
    with pytest.raises(ValueError, match="Holdout"):
        validate_report(report)

    report = _valid_report()
    report["datasets"]["reference_v3"]["dataset"]["source_labels"] = ["NSE"]
    with pytest.raises(ValueError, match="NSE_SIM"):
        validate_report(report)


def test_versioned_report_writer_never_overwrites(tmp_path) -> None:
    target = tmp_path / "existing-report.json"
    target.write_text("original", encoding="utf-8")

    with pytest.raises(FileExistsError):
        write_report(_valid_report(), target)

    assert target.read_text(encoding="utf-8") == "original"
