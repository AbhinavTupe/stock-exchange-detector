from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

import numpy as np
import pytest

from telemetry.anomaly_candidates import TelemetryRecord
from telemetry.evaluation_phase45 import (
    DATASET_DAYS,
    DATASET_INTERVAL_SECONDS,
    DATASET_SEED,
    DATASET_START_DATE,
    DATASET_VERSION,
    REPORT_VERSION,
    _candidate_validation_scores,
    generate_dataset,
    validate_report,
    write_report,
)
from telemetry.evaluation_phase41 import chronological_split
from telemetry.reference_dataset import (
    ReferenceDatasetSettings,
    _serialize_samples,
)


def test_fixed_dataset_settings_are_fresh_and_chronological() -> None:
    assert DATASET_SEED == 451017
    assert DATASET_START_DATE == date(2026, 11, 2)
    assert DATASET_DAYS == 42
    assert DATASET_INTERVAL_SECONDS == 60
    assert DATASET_VERSION == "reference_v6"


def test_generator_refuses_existing_phase45_dataset_path(tmp_path) -> None:
    target = tmp_path / DATASET_VERSION
    target.mkdir()
    marker = target / "keep.txt"
    marker.write_text("unchanged", encoding="utf-8")
    before = hashlib.sha256(marker.read_bytes()).hexdigest()

    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        generate_dataset(target)

    assert hashlib.sha256(marker.read_bytes()).hexdigest() == before


def test_report_writer_refuses_overwrite(tmp_path) -> None:
    path = tmp_path / f"{REPORT_VERSION}.json"
    path.write_text('{"preserve":true}', encoding="utf-8")
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(FileExistsError):
        write_report({}, path)

    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_report_validator_rejects_non_synthetic_or_holdout_tuned_reports() -> None:
    report = {
        "report_version": REPORT_VERSION,
        "synthetic_only": False,
        "methodology": {"holdout_used_for_model_or_threshold_selection": True},
    }
    with pytest.raises(ValueError, match="synthetic-only"):
        validate_report(report)


def test_candidate_calibration_scores_ignore_holdout_residuals() -> None:
    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    records = [
        TelemetryRecord(
            timestamp=start + timedelta(minutes=index),
            cpu_pct=40.0,
            ram_pct=50.0,
            throughput_tps=100,
            session_phase="weekday_off_session",
            workload_profile="weekday_off_session",
        )
        for index in range(28)
    ]
    split = {"train_end_index": 18, "validation_end_index": 22}
    screen = {"median_cpu_pct": 40.0, "cutoff_deviation_pct": 10.0}
    residuals = np.arange(28, dtype=np.float64)
    changed_holdout = residuals.copy()
    changed_holdout[22:] = 9999.0

    original, _, _ = _candidate_validation_scores(
        residuals, records, split, screen
    )
    altered, _, _ = _candidate_validation_scores(
        changed_holdout, records, split, screen
    )

    assert original == altered


def test_chronological_split_uses_disjoint_local_dates() -> None:
    start = datetime(2026, 11, 2, tzinfo=timezone.utc)
    records = [
        TelemetryRecord(
            timestamp=start + timedelta(days=index),
            cpu_pct=40.0,
            ram_pct=50.0,
            throughput_tps=100,
            session_phase="weekday_off_session",
            workload_profile="weekday_off_session",
        )
        for index in range(14)
    ]
    split = chronological_split(records)

    assert split["train_end_local_date_exclusive"] <= split[
        "validation_end_local_date_exclusive"
    ]
    assert split["validation_end_local_date_exclusive"] <= split[
        "holdout_start_local_date"
    ]
    assert split["train_end_index"] < split["validation_end_index"] < len(records)


def test_dataset_serialization_is_reproducible_with_phase45_seed() -> None:
    settings = ReferenceDatasetSettings(
        seed=DATASET_SEED,
        start_date_local=DATASET_START_DATE,
        days=14,
        sample_interval_seconds=DATASET_INTERVAL_SECONDS,
        dataset_version=DATASET_VERSION,
    )

    first = hashlib.sha256(_serialize_samples(settings)).hexdigest()
    second = hashlib.sha256(_serialize_samples(settings)).hexdigest()

    assert first == second


def test_new_report_has_no_injected_dataset_labels_when_built() -> None:
    root = Path(__file__).resolve().parents[1]
    required_manifests = [
        root / "data" / f"reference_v{version}" / "manifest.json"
        for version in range(1, 6)
    ]
    missing = [path for path in required_manifests if not path.is_file()]
    if missing:
        pytest.skip(
            "Required ignored artifact(s) are absent: "
            + ", ".join(str(path) for path in missing)
        )
    prior_seeds = {
        int(
            json.loads(
                (root / "data" / f"reference_v{version}" / "manifest.json").read_text()
            )["generation_settings"]["seed"]
        )
        for version in range(1, 6)
    }

    assert DATASET_SEED not in prior_seeds


def test_phase43_v2_artifacts_and_database_hashes_remain_unchanged() -> None:
    root = Path(__file__).resolve().parents[1]
    expected_hashes = {
        "data/evaluations/phase4_3_cpu_forecast_v2.json":
            "0d3e673537e9b9444a77a4d0ce3e04af7cfddac17ec221f1d247dd63e7ad8a08",
        "data/reference_v2/samples.csv":
            "ec1bed30e93a1365d711fb55440a59b837dd07f46f5879e16237eb1089291da0",
        "data/reference_v2/manifest.json":
            "0b75ebe03a7c8551c515a374126e718cc1148b48388dcd0f1631052fe6d7faea",
        "data/reference_v3/samples.csv":
            "8d34f3efdaa6b461a44f9e35e45ae327c2cb3c2ec5a6ca27ed74f400213e1241",
        "data/reference_v3/manifest.json":
            "6a433d0b6decf4875a090fb219bcbfa74cda3095c4f3ab826689139ba6ceca7c",
        "data/reference_v4/samples.csv":
            "800fd57ab30f4eb85def27b9b1b1cf4c90cab1700701ccf5d72a9ce698688194",
        "data/reference_v4/manifest.json":
            "f4d41ae5ea83515bbe285cb7e4ec47125e3265c7670e8d29bcc3e68d715f7e90",
        "data/reference_v5/samples.csv":
            "21c09a97a9c5aa45afea1356740d5fe2aaac2df06cbb09f1a826c2245d680325",
        "data/reference_v5/manifest.json":
            "0b915b2345382c237cb3d577878b1bceb766d0bb8423ace652b399b387a99903",
        "data/backups/telemetry-pre-phase3-5b-20261029-122431.db":
            "58ce5f6fc492d51df5ca301c7da959071c83746d1cb3d828a7bd7c8efbcbfd51",
    }

    required_paths = [root / path for path in expected_hashes]
    live_database = root / "data" / "telemetry.db"
    required_paths.append(live_database)
    missing = [path for path in required_paths if not path.is_file()]
    if missing:
        pytest.skip(
            "Required ignored artifact(s) are absent: "
            + ", ".join(str(path) for path in missing)
        )

    for relative_path, expected in expected_hashes.items():
        actual = hashlib.sha256((root / relative_path).read_bytes()).hexdigest()
        assert actual == expected, relative_path

    initial_hash = hashlib.sha256(live_database.read_bytes()).digest()
    uri = f"{live_database.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection, connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {
            "telemetry_samples",
            "anomaly_events",
            "anomaly_observations",
            "anomaly_analysis_15m",
        } <= tables
        assert "historical_dataset_metadata" not in tables
        assert "simulation_mode_metadata" not in tables
        sample_count, earliest, latest = connection.execute(
            "SELECT COUNT(*), MIN(timestamp_utc), MAX(timestamp_utc) "
            "FROM telemetry_samples"
        ).fetchone()
        assert sample_count > 0
        assert earliest is not None and latest is not None and earliest <= latest

    assert hashlib.sha256(live_database.read_bytes()).digest() == initial_hash
