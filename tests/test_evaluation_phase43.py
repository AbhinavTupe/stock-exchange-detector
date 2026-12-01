from datetime import datetime, timedelta, timezone
import hashlib
import pytest

from telemetry.anomaly_candidates import TelemetryRecord
from telemetry.evaluation_phase41 import SESSION_CATEGORIES, chronological_split
from telemetry.evaluation_phase43 import (
    DEFAULT_DATASETS,
    DETECTOR_NAMES,
    REPORT_VERSION,
    _causal_training_values,
    _fit_and_calibrate,
    load_records,
    validate_report,
    write_report,
)
from telemetry.reference_dataset import (
    ReferenceDatasetSettings,
    generate_reference_dataset,
)


def _record(timestamp: datetime, cpu: float) -> TelemetryRecord:
    return TelemetryRecord(
        timestamp=timestamp,
        cpu_pct=cpu,
        ram_pct=50.0,
        throughput_tps=100,
        session_phase="weekday_off_session",
        workload_profile="weekday_off_session",
    )


def _calibration_records(holdout_cpu: float | None = None) -> list[TelemetryRecord]:
    start = datetime(2026, 8, 16, 18, 30, tzinfo=timezone.utc)
    records = []
    for index in range(14 * 24):
        cpu = 35.0 + (index % 9) * 0.3
        timestamp = start + timedelta(hours=index)
        if holdout_cpu is not None and timestamp >= start + timedelta(days=11):
            cpu = holdout_cpu + (index % 3) * 0.1
        records.append(_record(timestamp, cpu))
    return records


def _valid_report() -> dict:
    normal = {
        detector: {
            session: {
                "samples": 1,
                "false_positives": 0,
                "false_positive_rate": 0.0,
            }
            for session in SESSION_CATEGORIES
        }
        for detector in DETECTOR_NAMES
    }
    incidents = {}
    contamination = {}
    for detector in DETECTOR_NAMES:
        incidents[detector] = {}
        for duration in ("1", "20"):
            incidents[detector][duration] = {
                "session:opening": {
                    f"+{magnitude}": {
                        "incidents": 1,
                        "detected_incidents": 0,
                        "missed_incidents": 1,
                        "incident_detection_rate": 0.0,
                        "incident_samples": int(duration),
                        "detected_samples": 0,
                        "sample_detection_rate": 0.0,
                        "mean_detection_delay_samples": None,
                        "mean_detection_delay_seconds": None,
                    }
                    for magnitude in (5, 15, 30)
                }
            }
        contamination[detector] = {
            "injected_update_rejections": 0,
            "injected_update_accepts": 0,
            "injected_update_attempts": 0,
            "training_or_validation_injected_rows": 0,
        }
    return {
        "report_version": REPORT_VERSION,
        "synthetic_only": True,
        "methodology": {
            "phase2_4_detector_modified": False,
            "phase4_1_candidate_modified": False,
            "phase4_2_candidate_modified": False,
            "production_or_database_changes": False,
            "validation_calibration": {
                "holdout_used_for_model_or_threshold_selection": False,
                "session_specific_thresholds": False,
            },
            "real_exchange_data": False,
        },
        "datasets": {
            "reference_v5": {
                "dataset": {
                    "source_labels": ["NSE_SIM"],
                    "injected_rows": 0,
                },
                "split": {
                    "training_samples": 1,
                    "validation_samples": 1,
                    "holdout_samples": len(SESSION_CATEGORIES),
                    "normal_scored_samples_full_holdout": len(SESSION_CATEGORIES),
                    "normal_scored_samples_sampled_windows": len(SESSION_CATEGORIES),
                },
                "validation_calibration": {
                    "cpu_forecast_phase4_1": {},
                    "cpu_forecast_phase4_2_rolling_residual": {},
                    "cpu_forecast_phase4_3_rolling_median_residual": {},
                },
                "holdout_normal_full": normal,
                "holdout_normal_sampled": normal,
                "holdout_transition_false_positives_full": {
                    detector: {} for detector in DETECTOR_NAMES
                },
                "holdout_transition_false_positives_sampled": {
                    detector: {} for detector in DETECTOR_NAMES
                },
                "holdout_incidents": incidents,
                "baseline_contamination": contamination,
            }
        },
    }


def test_chronological_split_keeps_local_calendar_dates_disjoint() -> None:
    start = datetime(2026, 8, 16, 18, 30, tzinfo=timezone.utc)
    records = [
        _record(start + timedelta(days=index), 40.0 + index)
        for index in range(14)
    ]

    split = chronological_split(records)

    assert split["train_end_index"] == 8
    assert split["validation_end_index"] == 11
    assert split["train_end_local_date_exclusive"] == "2026-08-25"
    assert split["validation_end_local_date_exclusive"] == "2026-08-28"


def test_suspected_training_values_are_excluded_and_replaced_causally() -> None:
    records = _calibration_records()
    records[80] = _record(records[80].timestamp, 99.0)
    records[200] = _record(records[200].timestamp, 99.0)
    records[280] = _record(records[280].timestamp, 99.0)
    split = chronological_split(records)

    model_cpu, accepted_mask, screen = _causal_training_values(
        records, split["train_end_index"]
    )

    assert not accepted_mask[80]
    assert model_cpu[80] == pytest.approx(36.2)
    assert model_cpu[200] == pytest.approx(36.2)
    assert model_cpu[280] == pytest.approx(36.2)
    assert screen["causal_replacements"] >= 1
    assert screen["replaced_suspected_values_in_lag_history"] >= 1
    assert screen["post_training_suspected_inputs_replaced"] >= 2


def test_validation_calibration_is_independent_of_holdout_values() -> None:
    records = _calibration_records()
    changed_holdout = _calibration_records(holdout_cpu=90.0)
    split = chronological_split(records)

    original = _fit_and_calibrate(records, split)
    altered = _fit_and_calibrate(changed_holdout, split)

    assert original[3] == altered[3]
    assert original[7]["training_samples_used"] == altered[7]["training_samples_used"]


def test_reference_v5_is_clean_hashed_and_cutoff_is_applied() -> None:
    dataset_path = next(
        path for path in DEFAULT_DATASETS if path.parent.name == "reference_v5"
    )
    if not dataset_path.is_file():
        pytest.skip(
            f"Required ignored artifact is absent: {dataset_path.resolve()}"
        )
    records, metadata = load_records(dataset_path)

    assert metadata["source_labels"] == ["NSE_SIM"]
    assert metadata["injected_rows"] == 0
    assert metadata["included_samples"] == 60480
    assert records[0].timestamp.isoformat() == "2026-08-30T18:30:00+00:00"
    assert records[-1].timestamp.isoformat() == "2026-10-11T18:29:00+00:00"
    assert len(metadata["csv_sha256"]) == 64


def test_generator_refuses_an_existing_dataset_path(tmp_path) -> None:
    target = tmp_path / "reference_v99"
    target.mkdir()
    marker = target / "keep.txt"
    marker.write_text("unchanged", encoding="utf-8")
    before = hashlib.sha256(marker.read_bytes()).hexdigest()

    with pytest.raises(FileExistsError):
        generate_reference_dataset(
            target,
            ReferenceDatasetSettings(
                seed=9991,
                start_date_local=datetime(2026, 8, 31).date(),
                days=14,
                dataset_version="reference_v99",
            ),
        )

    assert hashlib.sha256(marker.read_bytes()).hexdigest() == before


def test_report_validation_rejects_holdout_tuning_and_wrong_labels() -> None:
    report = _valid_report()
    validate_report(report)

    report["methodology"]["validation_calibration"][
        "holdout_used_for_model_or_threshold_selection"
    ] = True
    with pytest.raises(ValueError, match="Holdout"):
        validate_report(report)

    report = _valid_report()
    report["datasets"]["reference_v5"]["dataset"]["source_labels"] = ["NSE"]
    with pytest.raises(ValueError, match="NSE_SIM"):
        validate_report(report)


def test_report_writer_never_overwrites_existing_files(tmp_path) -> None:
    target = tmp_path / "phase4_3.json"
    target.write_text("prior contents", encoding="utf-8")

    with pytest.raises(FileExistsError):
        write_report(_valid_report(), target)

    assert target.read_text(encoding="utf-8") == "prior contents"
