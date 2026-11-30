from datetime import datetime, timedelta, timezone

import pytest

from telemetry.anomaly_candidates import TelemetryRecord
from telemetry.evaluation_phase41 import (
    REPORT_VERSION,
    _transition_results,
    chronological_split,
    validate_report,
    write_report,
)


def _record(day: int, category: str) -> TelemetryRecord:
    return TelemetryRecord(
        timestamp=datetime(2026, 10, day, tzinfo=timezone.utc),
        cpu_pct=40.0,
        ram_pct=50.0,
        throughput_tps=100,
        session_phase=category,
        workload_profile=(
            "weekday_market_session"
            if category in {"opening", "midday", "closing"}
            else category
        ),
    )


def test_chronological_split_uses_complete_local_calendar_days() -> None:
    records = [_record(day, "weekday_off_session") for day in range(1, 11)]

    split = chronological_split(records)

    assert split["train_start_local_date"] == "2026-10-01"
    assert split["train_end_local_date_exclusive"] == "2026-10-07"
    assert split["validation_end_local_date_exclusive"] == "2026-10-09"
    assert split["train_end_index"] == 6
    assert split["validation_end_index"] == 8


def test_transition_report_separates_boundary_and_subsequent_samples() -> None:
    records = []
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    categories = ["opening"] + ["midday"] * 61
    for index, category in enumerate(categories):
        records.append(
            TelemetryRecord(
                timestamp=start + timedelta(minutes=index),
                cpu_pct=40,
                ram_pct=50,
                throughput_tps=100,
                session_phase=category,
                workload_profile="weekday_market_session",
            )
        )
    split = {
        "validation_end_index": 0,
    }

    report = _transition_results(
        records,
        split,
        {"candidate": [False, True] + [False] * 60},
    )
    transition = report["candidate"]["opening->midday"]

    assert transition["boundaries"] == 1
    assert transition["boundary_samples"] == 1
    assert transition["boundary_false_positives"] == 1
    assert transition["subsequent_samples"] == 60
    assert transition["subsequent_false_positives"] == 0


def test_candidate_report_validation_rejects_holdout_tuning() -> None:
    base = {
        "report_version": REPORT_VERSION,
        "protocol": {
            "holdout_used_for_model_or_threshold_selection": True,
            "injected_or_flagged_observations_used_for_training": False,
            "session_specific_thresholds_or_rules": False,
            "split": {
                "training_samples": 1,
                "validation_samples": 1,
                "holdout_samples": 1,
            },
        },
        "holdout_normal": {
            name: {
                session: {"samples": 1, "false_positives": 0}
                for session in (
                    "opening",
                    "midday",
                    "closing",
                    "weekday_off_session",
                    "weekend",
                )
            }
            for name in (
                "cpu_forecast",
                "isolation_forest",
                "adaptive_statistical",
            )
        },
        "baseline_contamination": {
            name: {"injected_update_accepts": 0}
            for name in (
                "cpu_forecast",
                "isolation_forest",
                "adaptive_statistical",
            )
        },
    }

    with pytest.raises(ValueError, match="Holdout data"):
        validate_report(base)


def test_versioned_candidate_report_writer_never_overwrites(tmp_path) -> None:
    target = tmp_path / "candidate-report.json"
    target.write_text("original", encoding="utf-8")
    report = {
        "report_version": REPORT_VERSION,
        "protocol": {
            "holdout_used_for_model_or_threshold_selection": False,
            "injected_or_flagged_observations_used_for_training": False,
            "session_specific_thresholds_or_rules": False,
            "split": {
                "training_samples": 1,
                "validation_samples": 1,
                "holdout_samples": 1,
            },
        },
        "holdout_normal": {
            name: {
                session: {"samples": 1, "false_positives": 0}
                for session in (
                    "opening",
                    "midday",
                    "closing",
                    "weekday_off_session",
                    "weekend",
                )
            }
            for name in (
                "cpu_forecast",
                "isolation_forest",
                "adaptive_statistical",
            )
        },
        "baseline_contamination": {
            name: {"injected_update_accepts": 0}
            for name in (
                "cpu_forecast",
                "isolation_forest",
                "adaptive_statistical",
            )
        },
    }

    with pytest.raises(FileExistsError):
        write_report(report, target)

    assert target.read_text(encoding="utf-8") == "original"
