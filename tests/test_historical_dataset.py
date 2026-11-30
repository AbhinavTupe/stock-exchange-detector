from datetime import datetime, timezone
import json
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from telemetry.config import parse_market_sessions
from telemetry.historical_dataset import (
    generate_historical_dataset,
    validate_historical_dataset,
)


INDIA = ZoneInfo("Asia/Kolkata")


def test_generates_separate_two_day_synthetic_database_with_full_coverage(
    tmp_path,
) -> None:
    database_path = tmp_path / "historical.db"
    start = datetime(2026, 10, 30, 0, 0, tzinfo=INDIA)

    report = generate_historical_dataset(
        database_path,
        start=start,
        days=2,
        seed=401,
        market_sessions=parse_market_sessions("09:15-15:30"),
        live_database_path=tmp_path / "live.db",
        analyze_15m=True,
    )

    assert report["complete"] is True
    assert report["origin"] == "historical_synthetic"
    assert report["simulation_only"] is True
    assert report["sample_count"] == 2 * 24 * 60 * 60
    assert report["missing_timestamps"] == 0
    assert report["duplicate_timestamps"] == 0
    assert report["non_one_second_intervals"] == 0
    assert report["weekday_weekend_distribution"] == {
        "weekday": 24 * 60 * 60,
        "weekend": 24 * 60 * 60,
    }
    assert report["session_distribution"]["weekend"] == 24 * 60 * 60
    assert report["session_distribution"]["opening"] > 0
    assert report["session_distribution"]["midday"] > 0
    assert report["session_distribution"]["closing"] > 0
    assert report["offline_15m_analysis"]["processed_windows"] == 2 * 24 * 4
    assert report["offline_15m_analysis"]["accuracy_metrics"] is None
    assert report["metrics"]["cpu_utilization_pct"]["minimum"] >= 0
    assert report["metrics"]["cpu_utilization_pct"]["maximum"] <= 100
    assert report["metric_correlations"]["cpu_ram"] > 0
    assert report["metric_correlations"]["cpu_throughput"] > 0
    assert report["database_size_bytes"] == database_path.stat().st_size

    with sqlite3.connect(database_path) as connection:
        live_schema = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='telemetry_samples'"
        ).fetchone()
        count = connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone()[0]
        context = json.loads(
            connection.execute(
                "SELECT workload_context_json FROM telemetry_samples "
                "ORDER BY timestamp_utc LIMIT 1"
            ).fetchone()[0]
        )

    assert live_schema == ("telemetry_samples",)
    assert count == report["sample_count"]
    assert context["data_origin"] == "historical_synthetic"
    assert context["simulation_only"] is True
    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM anomaly_analysis_15m"
        ).fetchone()[0] == 2 * 24 * 4


def test_historical_output_cannot_be_the_live_database(tmp_path) -> None:
    database_path = tmp_path / "shared.db"

    with pytest.raises(ValueError, match="must not use the live telemetry"):
        generate_historical_dataset(
            database_path,
            days=1,
            live_database_path=database_path,
        )

    assert not database_path.exists()


def test_historical_output_cannot_be_the_accelerated_simulation_database(
    tmp_path,
) -> None:
    database_path = tmp_path / "simulation.db"

    with pytest.raises(ValueError, match="accelerated simulation database"):
        generate_historical_dataset(
            database_path,
            days=1,
            simulation_database_path=database_path,
        )

    assert not database_path.exists()


def test_worker_refuses_to_open_historical_database(tmp_path) -> None:
    from telemetry.worker import _reject_historical_database

    database_path = tmp_path / "historical.db"
    generate_historical_dataset(
        database_path,
        start=datetime(2026, 10, 26, tzinfo=timezone.utc),
        days=1,
        seed=403,
        market_sessions=parse_market_sessions("09:15-15:30"),
        live_database_path=tmp_path / "live.db",
    )

    with pytest.raises(ValueError, match="cannot use an isolated historical"):
        _reject_historical_database(database_path)


def test_existing_historical_output_is_not_overwritten_without_opt_in(
    tmp_path,
) -> None:
    database_path = tmp_path / "existing.db"
    database_path.write_text("existing", encoding="utf-8")

    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        generate_historical_dataset(
            database_path,
            start=datetime(2026, 10, 26, tzinfo=timezone.utc),
            days=1,
            live_database_path=tmp_path / "live.db",
        )

    assert database_path.read_text(encoding="utf-8") == "existing"


def test_validation_detects_deleted_historical_sample(tmp_path) -> None:
    database_path = tmp_path / "missing-sample.db"
    start = datetime(2026, 10, 26, tzinfo=timezone.utc)
    generate_historical_dataset(
        database_path,
        start=start,
        days=1,
        seed=402,
        market_sessions=parse_market_sessions("09:15-15:30"),
        live_database_path=tmp_path / "live.db",
    )
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "DELETE FROM telemetry_samples WHERE timestamp_utc = "
            "(SELECT timestamp_utc FROM telemetry_samples "
            "ORDER BY timestamp_utc LIMIT 1 OFFSET 10000)"
        )

    report = validate_historical_dataset(
        database_path,
        expected_start_utc=start,
        expected_days=1,
    )

    assert report["complete"] is False
    assert report["sample_count"] == 24 * 60 * 60 - 1
    assert report["missing_timestamps"] == 1
    assert report["non_one_second_intervals"] == 1
