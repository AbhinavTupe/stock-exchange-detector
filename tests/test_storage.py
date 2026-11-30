import json
import sqlite3
from datetime import datetime, timezone

from telemetry.config import parse_market_sessions
from telemetry.generator import generate_sample
from telemetry.storage import initialize_database, save_sample


def test_persists_timestamp_metrics_label_and_workload_context(tmp_path) -> None:
    database_path = tmp_path / "nested" / "telemetry.db"
    initialize_database(database_path)
    sample = generate_sample(
        datetime(2026, 10, 27, 4, 0, tzinfo=timezone.utc),
        parse_market_sessions("09:15-15:30"),
    )

    save_sample(database_path, sample)

    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT timestamp_utc, source_label, cpu_utilization_pct,
                   ram_utilization_pct, transaction_throughput_tps,
                   workload_context_json
            FROM telemetry_samples
            """
        ).fetchone()

    assert row is not None
    assert row[0] == sample.timestamp.isoformat()
    assert row[1] == "NSE_SIM"
    assert row[2] == sample.cpu_utilization_pct
    assert row[3] == sample.ram_utilization_pct
    assert row[4] == sample.transaction_throughput_tps
    assert json.loads(row[5]) == sample.workload_context


def test_additively_migrates_existing_detector_state_table(tmp_path) -> None:
    database_path = tmp_path / "existing.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE detector_state (
                context_key TEXT PRIMARY KEY,
                cpu_history_json TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO detector_state (
                context_key, cpu_history_json, updated_at_utc
            ) VALUES ('weekday_market_session', '[40.0, 50.0]', '2026-10-27T00:00:00+00:00')
            """
        )

    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(detector_state)")
        }
        row = connection.execute(
            """
            SELECT cpu_history_json, residual_history_json, configuration_json
            FROM detector_state WHERE context_key = 'weekday_market_session'
            """
        ).fetchone()

    assert {
        "residual_history_json",
        "configuration_json",
        "baseline_quarantine_json",
        "last_evaluation_utc",
        "suspect_residual_history_json",
    }.issubset(columns)
    assert row == ("[40.0, 50.0]", "[]", "{}")

    with sqlite3.connect(database_path) as connection:
        runtime_row = connection.execute(
            """
            SELECT baseline_quarantine_json, last_evaluation_utc,
                   suspect_residual_history_json
            FROM detector_state WHERE context_key = 'weekday_market_session'
            """
        ).fetchone()
    assert runtime_row == ("[]", None, "[]")


def test_additively_migrates_existing_anomaly_events_table(tmp_path) -> None:
    database_path = tmp_path / "existing-events.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE anomaly_events (
                timestamp_utc TEXT PRIMARY KEY,
                host_label TEXT NOT NULL,
                source_label TEXT NOT NULL,
                actual_cpu_pct REAL NOT NULL,
                expected_cpu_pct REAL NOT NULL,
                dynamic_threshold_pct REAL NOT NULL,
                anomaly_score REAL NOT NULL,
                severity TEXT NOT NULL,
                explanation TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO anomaly_events VALUES (
                '2026-10-27T00:00:00+00:00', 'synthetic-host', 'NSE_SIM',
                95, 50, 20, 3, 'high', 'test event'
            )
            """
        )

    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(anomaly_events)")
        }
        row = connection.execute(
            """
            SELECT timestamp_utc, last_timestamp_utc, sample_count,
                   max_anomaly_score, workload_context_key
            FROM anomaly_events
            """
        ).fetchone()

    assert {
        "last_timestamp_utc",
        "sample_count",
        "max_anomaly_score",
        "workload_context_key",
        "closed_at_utc",
    }.issubset(columns)
    assert row == (
        "2026-10-27T00:00:00+00:00",
        "2026-10-27T00:00:00+00:00",
        1,
        3.0,
        "",
    )


def test_initializes_15m_analysis_schema_idempotently(tmp_path) -> None:
    database_path = tmp_path / "15m-schema.db"
    initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO anomaly_analysis_15m (
                target_start_utc, target_end_utc, reference_start_utc,
                reference_end_utc, session_label, reference_sample_count,
                reference_usable_sample_count, reference_expected_sample_count,
                reference_raw_coverage_pct, reference_coverage_pct,
                target_sample_count, target_expected_sample_count,
                target_coverage_pct, anomaly_count,
                sustained_anomaly_duration_seconds, reference_excluded_count,
                reference_contaminated, target_invalid_count,
                reference_invalid_count, target_duplicate_second_count,
                reference_duplicate_second_count, status, explanation,
                analysis_timestamp_utc
            ) VALUES (
                '2026-10-27T00:00:00+00:00', '2026-10-27T00:15:00+00:00',
                '2026-10-26T23:30:00+00:00', '2026-10-27T00:00:00+00:00',
                'weekday_off_session', 1800, 1800, 1800, 100, 100,
                900, 900, 100, 0, 0, 0, 0, 0, 0, 0, 0, 'NORMAL',
                'No change.', '2026-10-27T00:15:01+00:00'
            )
            """
        )

    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            "SELECT status FROM anomaly_analysis_15m"
        ).fetchone()
        indexes = {
            entry[1]
            for entry in connection.execute(
                "PRAGMA index_list(anomaly_analysis_15m)"
            )
        }
    assert row == ("NORMAL",)
    assert "idx_anomaly_analysis_15m_end" in indexes


def test_initializes_bucket_analysis_schema_additively_and_idempotently(
    tmp_path,
) -> None:
    database_path = tmp_path / "bucket-schema.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE telemetry_samples (
                timestamp_utc TEXT PRIMARY KEY,
                source_label TEXT NOT NULL,
                cpu_utilization_pct REAL NOT NULL,
                ram_utilization_pct REAL NOT NULL,
                transaction_throughput_tps INTEGER NOT NULL,
                workload_context_json TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO telemetry_samples VALUES (
                '2026-10-26T03:45:00+00:00', 'NSE_SIM',
                50, 60, 1000, '{}'
            )
            """
        )

    initialize_database(database_path)
    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                """
                SELECT name FROM sqlite_master WHERE type = 'table'
                  AND name IN (
                      'market_calendar_dates',
                      'telemetry_buckets_15m',
                      'cpu_bucket_baselines_15m'
                  )
                """
            )
        }
        sample_count = connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone()[0]
        index_names = {
            row[1]
            for row in connection.execute("PRAGMA index_list(telemetry_buckets_15m)")
        }

    assert tables == {
        "market_calendar_dates",
        "telemetry_buckets_15m",
        "cpu_bucket_baselines_15m",
    }
    assert sample_count == 1
    assert "idx_telemetry_buckets_15m_comparable" in index_names
