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
    WRITE_MIRROR_ENV,
    postgres_mirror_failure_count,
)
from telemetry.postgres_verify import verify_copy
from telemetry.storage import initialize_database, save_sample
from telemetry.worker import process_sample


def test_default_mirror_is_off_and_sqlite_write_is_unchanged(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "default.db"
    monkeypatch.delenv(WRITE_MIRROR_ENV, raising=False)
    monkeypatch.delenv(POSTGRES_DSN_ENV, raising=False)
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


def test_postgres_failure_does_not_interrupt_worker_sqlite_write(
    tmp_path, monkeypatch, caplog
):
    database_path = tmp_path / "worker.db"
    dsn = "postgresql://mirror_test:fake@127.0.0.1:1/missing"
    monkeypatch.setenv(WRITE_MIRROR_ENV, "postgres")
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
