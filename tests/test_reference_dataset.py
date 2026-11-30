import csv
import json

import pytest

from telemetry.reference_dataset import (
    CSV_FILENAME,
    DEFAULT_START_DATE,
    ReferenceDatasetSettings,
    generate_reference_dataset,
    validate_dataset,
)


@pytest.fixture(scope="module")
def generated_dataset(tmp_path_factory):
    destination = tmp_path_factory.mktemp("reference") / "reference_v1"
    settings = ReferenceDatasetSettings(sample_interval_seconds=300)
    result = generate_reference_dataset(destination, settings)
    return destination, settings, result


def test_generates_clean_dataset_with_all_calendar_and_session_types(
    generated_dataset,
) -> None:
    destination, _, result = generated_dataset
    report = result["validation"]

    assert report["validation_passed"] is True
    assert report["sample_count"] == 14 * 24 * 12
    assert report["weekday_weekend_counts"] == {
        "weekday": 10 * 24 * 12,
        "weekend": 4 * 24 * 12,
    }
    assert all(report["session_phase_counts"][phase] > 0 for phase in (
        "opening", "midday", "closing", "weekday_off_session", "weekend"
    ))
    assert report["clean_sample_validation"]["injected_or_injection_marker_count"] == 0
    assert report["clean_sample_validation"]["has_anomaly_ground_truth_labels"] is False
    assert (destination / CSV_FILENAME).is_file()
    assert (destination / "manifest.json").is_file()
    assert not (destination / "telemetry.db").exists()


def test_validates_statistics_boundaries_transitions_and_daily_differences(
    generated_dataset,
) -> None:
    _, _, result = generated_dataset
    report = result["validation"]

    assert report["timestamp_range_utc"]["start"].startswith("2026-10-18T18:30:00")
    assert report["boundary_validation"]["checks_passed"] == 40
    assert report["boundary_validation"]["checks_total"] == 40
    assert report["boundary_validation"]["actual_phase_transitions"] == 43
    assert report["boundary_validation"]["expected_phase_transitions"] == 43
    assert report["timestamps_contiguous_at_configured_interval"] is True
    assert all(
        stats["count"] > 0 and stats["cpu"]["mad"] is not None
        for stats in report["session_statistics"].values()
    )
    assert all(
        result["consistent_all_days"]
        for result in report["daily_distribution_consistency"].values()
    )


def test_same_seed_and_configuration_reproduce_identical_csv(generated_dataset, tmp_path) -> None:
    _, settings, first_result = generated_dataset
    second_dir = tmp_path / "second"
    second_result = generate_reference_dataset(second_dir, settings)

    assert (second_dir / CSV_FILENAME).read_bytes() == (
        generated_dataset[0] / CSV_FILENAME
    ).read_bytes()
    assert (
        second_result["validation"]["reproducibility"][
            "same_seed_and_configuration_match"
        ]
        is True
    )
    assert first_result["validation"]["reproducibility"]["sha256"] == (
        second_result["validation"]["reproducibility"]["sha256"]
    )


def test_does_not_overwrite_an_existing_output_path(tmp_path) -> None:
    destination = tmp_path / "existing"
    destination.mkdir()
    marker = destination / "keep.txt"
    marker.write_text("existing output", encoding="utf-8")

    with pytest.raises(FileExistsError):
        generate_reference_dataset(
            destination,
            ReferenceDatasetSettings(
                seed=1,
                start_date_local=DEFAULT_START_DATE,
                sample_interval_seconds=300,
            ),
        )

    assert marker.read_text(encoding="utf-8") == "existing output"


def test_dataset_csv_preserves_metrics_source_and_context(generated_dataset) -> None:
    destination, _, _ = generated_dataset
    with (destination / CSV_FILENAME).open(
        "r", encoding="utf-8", newline=""
    ) as dataset_file:
        row = next(csv.DictReader(dataset_file))

    context = json.loads(row["workload_context_json"])
    assert row["source_label"] == "NSE_SIM"
    assert float(row["cpu_utilization_pct"]) >= 0
    assert float(row["ram_utilization_pct"]) >= 0
    assert int(row["transaction_throughput_tps"]) >= 0
    assert context["timezone"] == "Asia/Kolkata"
    assert context["anomaly_injected"] is False


def test_validation_rejects_non_boundary_aligned_interval() -> None:
    with pytest.raises(ValueError, match="session boundaries"):
        validate_dataset(
            "unused",
            ReferenceDatasetSettings(sample_interval_seconds=120),
        )


def test_validation_reports_injected_markers_and_out_of_range_metrics(
    generated_dataset, tmp_path
) -> None:
    source_dir, settings, _ = generated_dataset
    with (source_dir / CSV_FILENAME).open(
        "r", encoding="utf-8", newline=""
    ) as source_file:
        reader = csv.DictReader(source_file)
        fieldnames = reader.fieldnames
        rows = list(reader)
    assert fieldnames is not None

    rows[0]["cpu_utilization_pct"] = "101"
    context = json.loads(rows[0]["workload_context_json"])
    context["anomaly_injected"] = True
    rows[0]["workload_context_json"] = json.dumps(context, sort_keys=True)

    corrupted_dir = tmp_path / "corrupted"
    corrupted_dir.mkdir()
    with (corrupted_dir / CSV_FILENAME).open(
        "w", encoding="utf-8", newline=""
    ) as corrupted_file:
        writer = csv.DictWriter(corrupted_file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    report = validate_dataset(corrupted_dir, settings)

    assert report["validation_passed"] is False
    assert report["invalid_metric_counts"]["cpu_utilization_pct"] == 1
    assert report["clean_sample_validation"]["injected_or_injection_marker_count"] == 1
    assert report["reproducibility"]["same_seed_and_configuration_match"] is False
