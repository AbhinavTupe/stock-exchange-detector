from __future__ import annotations

import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.config import parse_market_sessions
from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.generator import generate_sample
from telemetry.postgres_backfill import backfill_database
from telemetry.postgres_copy import (
    POSTGRES_DSN_ENV,
    copy_database,
)
from telemetry.postgres_mirror import (
    POSTGRES_SCHEMA_ENV,
    WRITE_BACKEND_ENV,
    WRITE_MIRROR_ENV,
    postgres_mirror_failure_count,
    sqlite_write_connection,
    write_backend_mode,
)
from telemetry.postgres_verify import verify_copy
from telemetry.storage import (
    initialize_database,
    initialize_simulation_database,
    save_sample,
)
from telemetry.worker import process_sample


def test_default_mirror_is_off_and_sqlite_write_is_unchanged(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "default.db"
    monkeypatch.delenv(WRITE_BACKEND_ENV, raising=False)
    monkeypatch.delenv(WRITE_MIRROR_ENV, raising=False)
    monkeypatch.delenv(POSTGRES_DSN_ENV, raising=False)
    assert write_backend_mode() == "sqlite"
    initialize_database(database_path)
    sample = generate_sample(
        datetime(2026, 10, 27, 4, 0, tzinfo=timezone.utc),
        parse_market_sessions("09:15-15:30"),
    )

    save_sample(database_path, sample)

    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            "SELECT timestamp_utc FROM telemetry_samples"
        ).fetchone()
    assert row == (sample.timestamp.isoformat(),)


def test_invalid_write_backend_fails_before_opening_sqlite(tmp_path, monkeypatch):
    database_path = tmp_path / "invalid.db"
    monkeypatch.setenv(WRITE_BACKEND_ENV, "invalid")

    with pytest.raises(
        ValueError,
        match=f"{WRITE_BACKEND_ENV} must be 'sqlite' or 'postgres'",
    ):
        with sqlite_write_connection(database_path):
            pytest.fail("invalid backend must be rejected before yielding")

    assert not database_path.exists()


def test_health_exposes_mirror_failures_only_when_enabled(tmp_path, monkeypatch):
    database_path = tmp_path / "health.db"
    initialize_database(database_path)
    monkeypatch.setenv(WRITE_MIRROR_ENV, "postgres")
    monkeypatch.setenv("TELEMETRY_READ_BACKEND", "sqlite")
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "1")

    with TestClient(create_app(database_path)) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["postgres_mirror_failures"] == 0


@pytest.mark.parametrize("write_setting", ["mirror", "primary"])
def test_postgres_failure_does_not_interrupt_worker_sqlite_write(
    tmp_path, monkeypatch, caplog, write_setting
):
    database_path = tmp_path / "worker.db"
    dsn = "postgresql://mirror_test:fake@127.0.0.1:1/missing"
    monkeypatch.setenv(
        WRITE_BACKEND_ENV, "postgres" if write_setting == "primary" else "sqlite"
    )
    monkeypatch.setenv(
        WRITE_MIRROR_ENV, "postgres" if write_setting == "mirror" else "off"
    )
    monkeypatch.setenv(POSTGRES_DSN_ENV, dsn)
    monkeypatch.setenv(POSTGRES_SCHEMA_ENV, "stage3_failure_test")
    initialize_database(database_path)
    detector = CpuAnomalyDetector(
        build_reference_baselines(
            parse_market_sessions("09:15-15:30"),
            end_time=datetime(2026, 11, 1, tzinfo=timezone.utc),
        )
    )
    sample = generate_sample(
        datetime(2026, 10, 27, 4, 0, tzinfo=timezone.utc),
        parse_market_sessions("09:15-15:30"),
    )
    failures_before = postgres_mirror_failure_count()

    process_sample(database_path, detector, sample)

    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            "SELECT timestamp_utc FROM telemetry_samples"
        ).fetchone()
    assert row == (sample.timestamp.isoformat(),)
    deadline = time.monotonic() + 3
    while (
        postgres_mirror_failure_count() == failures_before
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    assert postgres_mirror_failure_count() > failures_before
    assert dsn not in caplog.text


@pytest.mark.skipif(
    not os.environ.get(POSTGRES_DSN_ENV),
    reason=f"PostgreSQL integration test needs {POSTGRES_DSN_ENV}",
)
def test_postgres_primary_transaction_keeps_sample_and_alert_atomic(
    tmp_path, monkeypatch
):
    dsn = os.environ[POSTGRES_DSN_ENV]
    database_path = tmp_path / "primary-atomicity.sqlite3"
    schema = f"primary_atomicity_{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv(WRITE_BACKEND_ENV, "sqlite")
    monkeypatch.setenv(WRITE_MIRROR_ENV, "off")
    initialize_simulation_database(database_path, 60)
    copied = copy_database(database_path, schema, dsn)
    assert len(copied.table_rows) == 16
    monkeypatch.setenv(WRITE_BACKEND_ENV, "postgres")
    monkeypatch.setenv(POSTGRES_SCHEMA_ENV, schema)

    def write_sample_and_alert(timestamp: str, *, fail: bool) -> None:
        with sqlite_write_connection(database_path) as connection:
            connection.execute(
                """
                INSERT INTO telemetry_samples (
                    timestamp_utc, source_label, cpu_utilization_pct,
                    ram_utilization_pct, transaction_throughput_tps,
                    workload_context_json
                ) VALUES (?, 'NSE_SIM', 91, 44, 1200, '{}')
                """,
                (timestamp,),
            )
            connection.execute(
                """
                INSERT INTO anomaly_events (
                    timestamp_utc, host_label, source_label, actual_cpu_pct,
                    expected_cpu_pct, dynamic_threshold_pct, anomaly_score,
                    severity, explanation, workload_context_key,
                    last_timestamp_utc, sample_count, max_anomaly_score
                ) VALUES (?, 'test-host', 'NSE_SIM', 91, 40, 70, 5,
                          'high', 'test alert', 'test-context', ?, 1, 5)
                """,
                (timestamp, timestamp),
            )
            if fail:
                connection.execute(
                    "INSERT INTO unavailable_mirror_table(id) VALUES (1)"
                )

    try:
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "CREATE TABLE unavailable_mirror_table "
                "(id INTEGER PRIMARY KEY)"
            )
        failures_before = postgres_mirror_failure_count()
        write_sample_and_alert("2026-12-01T10:00:00+00:00", fail=True)
        deadline = time.monotonic() + 5
        while (
            postgres_mirror_failure_count() == failures_before
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert postgres_mirror_failure_count() > failures_before
        with psycopg.connect(dsn) as connection:
            assert connection.execute(
                f'SELECT COUNT(*) FROM "{schema}".telemetry_samples'
            ).fetchone() == (0,)
            assert connection.execute(
                f'SELECT COUNT(*) FROM "{schema}".anomaly_events'
            ).fetchone() == (0,)

        with sqlite3.connect(database_path) as connection:
            connection.execute("DROP TABLE unavailable_mirror_table")
        write_sample_and_alert("2026-12-01T10:00:01+00:00", fail=False)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            report = verify_copy(database_path, schema, dsn)
            if report.ok:
                break
            time.sleep(0.05)
        assert report.ok, report.differences
        assert report.tables["telemetry_samples"].row_count == 2
        assert report.tables["anomaly_events"].row_count == 2
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'
            )


@pytest.mark.skipif(
    not os.environ.get(POSTGRES_DSN_ENV),
    reason=f"PostgreSQL integration test needs {POSTGRES_DSN_ENV}",
)
def test_postgres_primary_outage_falls_back_to_sqlite_and_backfills(
    tmp_path, monkeypatch
):
    dsn = os.environ[POSTGRES_DSN_ENV]
    database_path = tmp_path / "primary-outage.sqlite3"
    schema = f"primary_outage_{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv(WRITE_BACKEND_ENV, "sqlite")
    monkeypatch.setenv(WRITE_MIRROR_ENV, "off")
    initialize_simulation_database(database_path, 60)
    copied = copy_database(database_path, schema, dsn)
    assert len(copied.table_rows) == 16
    monkeypatch.setenv(WRITE_BACKEND_ENV, "postgres")
    monkeypatch.setenv(POSTGRES_SCHEMA_ENV, schema)
    monkeypatch.setenv(
        POSTGRES_DSN_ENV, "postgresql://test:fake@127.0.0.1:1/unavailable"
    )
    sample = generate_sample(
        datetime(2026, 10, 27, 4, 0, tzinfo=timezone.utc),
        parse_market_sessions("09:15-15:30"),
    )
    failures_before = postgres_mirror_failure_count()

    try:
        save_sample(database_path, sample)
        with sqlite3.connect(database_path) as connection:
            assert connection.execute(
                "SELECT timestamp_utc FROM telemetry_samples"
            ).fetchone() == (sample.timestamp.isoformat(),)
        deadline = time.monotonic() + 5
        while (
            postgres_mirror_failure_count() == failures_before
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert postgres_mirror_failure_count() > failures_before

        monkeypatch.setenv(POSTGRES_DSN_ENV, dsn)
        backfill_database(database_path, schema, dsn)
        report = verify_copy(database_path, schema, dsn)
        assert report.ok, report.differences
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'
            )


@pytest.mark.skipif(
    not os.environ.get(POSTGRES_DSN_ENV),
    reason=f"PostgreSQL integration test needs {POSTGRES_DSN_ENV}",
)
def test_backfill_repairs_missing_rows_and_resets_sequences(tmp_path):
    dsn = os.environ[POSTGRES_DSN_ENV]
    source = tmp_path / "backfill.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.executescript(
            """
            CREATE TABLE samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                value TEXT NOT NULL
            );
            INSERT INTO samples(value) VALUES ('before');
            """
        )
    schema = f"stage3_backfill_{uuid.uuid4().hex[:12]}"
    try:
        copy_database(source, schema, dsn)
        with psycopg.connect(dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT nextval(pg_get_serial_sequence(%s, %s))",
                    (f'"{schema}"."samples"', "id"),
                )
                assert cursor.fetchone() == (2,)
        with sqlite3.connect(source) as connection:
            connection.execute(
                "INSERT INTO samples(value) VALUES ('during-outage')"
            )
        backfill_database(source, schema, dsn)
        backfill_database(source, schema, dsn)
        report = verify_copy(source, schema, dsn)
        assert report.ok, report.differences
        assert report.tables["samples"].row_count == 2
        with psycopg.connect(dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT nextval(pg_get_serial_sequence(%s, %s))",
                    (f'"{schema}"."samples"', "id"),
                )
                assert cursor.fetchone() == (3,)
    finally:
        with psycopg.connect(dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,)
                )
                if cursor.fetchone():
                    cursor.execute(
                        f'DROP SCHEMA "{schema}" CASCADE'
                    )
