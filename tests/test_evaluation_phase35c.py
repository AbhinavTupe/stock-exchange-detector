import csv
from datetime import datetime
import json

import pytest

from telemetry.evaluation_phase35c import (
    CANONICAL_SESSIONS,
    CHRONOLOGICAL_BOUNDARIES,
    REPORT_VERSION,
    _chronological_transitions,
    _normal_scenarios,
    _reference_csv_replay,
    validate_report,
    write_report,
)
from telemetry.generator import generate_sample


def test_canonical_normal_scenarios_report_all_session_denominators() -> None:
    report = _normal_scenarios((850001,), CANONICAL_SESSIONS)

    assert set(report) == {
        "opening",
        "midday",
        "closing",
        "weekday_off_session",
        "weekend",
    }
    assert {
        session: metrics["samples"] for session, metrics in report.items()
    } == {
        "opening": 500,
        "midday": 500,
        "closing": 500,
        "weekday_off_session": 500,
        "weekend": 1000,
    }
    assert all(
        0 <= metrics["false_positives"] <= metrics["samples"]
        for metrics in report.values()
    )


def test_chronological_transition_counts_keep_boundary_separate() -> None:
    report = _chronological_transitions(850002)
    categories = report["by_category"]

    assert report["chronological_order"] == [
        name for name, _ in CHRONOLOGICAL_BOUNDARIES
    ]
    assert categories["preceding_30_seconds"]["samples"] == (
        30 * len(CHRONOLOGICAL_BOUNDARIES)
    )
    assert categories["boundary_sample"]["samples"] == len(
        CHRONOLOGICAL_BOUNDARIES
    )
    assert categories["subsequent_60_seconds"]["samples"] == (
        60 * len(CHRONOLOGICAL_BOUNDARIES)
    )
    assert set(report["by_boundary"]) == {
        name for name, _ in CHRONOLOGICAL_BOUNDARIES
    }


def test_reference_csv_replay_uses_rows_and_excludes_future_timestamps(
    tmp_path,
) -> None:
    csv_path = tmp_path / "samples.csv"
    timestamps = (
        datetime.fromisoformat("2026-10-28T03:44:00+00:00"),
        datetime.fromisoformat("2026-10-28T03:45:00+00:00"),
        datetime.fromisoformat("2026-10-28T03:46:00+00:00"),
        datetime.fromisoformat("2026-10-28T03:47:00+00:00"),
    )
    with csv_path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(
            output,
            fieldnames=(
                "timestamp_utc",
                "source_label",
                "cpu_utilization_pct",
                "ram_utilization_pct",
                "transaction_throughput_tps",
                "workload_context_json",
            ),
        )
        writer.writeheader()
        for timestamp in timestamps:
            sample = generate_sample(timestamp, CANONICAL_SESSIONS)
            writer.writerow(
                {
                    "timestamp_utc": sample.timestamp.isoformat(),
                    "source_label": sample.source_label,
                    "cpu_utilization_pct": sample.cpu_utilization_pct,
                    "ram_utilization_pct": sample.ram_utilization_pct,
                    "transaction_throughput_tps": (
                        sample.transaction_throughput_tps
                    ),
                    "workload_context_json": json.dumps(
                        sample.workload_context, sort_keys=True
                    ),
                }
            )

    report = _reference_csv_replay(
        csv_path, datetime.fromisoformat("2026-10-28T03:46:00+00:00")
    )

    assert report["mode"] == "actual chronological replay of timestamped CSV rows"
    assert report["by_session"]["all"]["samples"] == 3
    assert report["future_rows_excluded"] == 1
    assert report["source_labels"] == ["NSE_SIM"]
    assert report["injected_marker_rows"] == 0
    assert report["transition_samples"]["opening"]["boundary_samples"] == 1
    assert report["transition_samples"]["opening"]["subsequent_samples"] == 1


def test_report_writer_refuses_to_overwrite_an_existing_version(tmp_path) -> None:
    minimal_report = {
        "report_version": REPORT_VERSION,
        "methodology": {
            "seed_protocol": {"holdout_used_for_tuning": False}
        },
        "legacy_phase_2_4": {"acceptance": {"status": "PASS"}},
        "reference_v2_csv_replay": {
            "injected_marker_rows": 0,
            "source_labels": ["NSE_SIM"],
        },
        "canonical_generator_scenarios": {
            "normal_false_positives": {
                cohort: {
                    session: {"samples": 1, "false_positives": 0}
                    for session in (
                        "opening",
                        "midday",
                        "closing",
                        "weekday_off_session",
                        "weekend",
                    )
                }
                for cohort in ("development", "holdout")
            },
            "chronological_transitions_by_holdout_seed": {
                "seed": {
                    "by_category": {
                        "boundary_sample": {
                            "samples": len(CHRONOLOGICAL_BOUNDARIES)
                        },
                        "subsequent_60_seconds": {
                            "samples": 60 * len(CHRONOLOGICAL_BOUNDARIES)
                        },
                    }
                }
            },
        },
    }
    validate_report(minimal_report)
    target = tmp_path / "phase3_5c_evaluation_v1.json"
    target.write_text("existing report", encoding="utf-8")

    with pytest.raises(FileExistsError):
        write_report(minimal_report, target)

    assert target.read_text(encoding="utf-8") == "existing report"
