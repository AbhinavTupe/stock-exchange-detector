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
    _drain_one_primary_transaction,
    postgres_mirror_failure_count,
    postgres_primary_outbox_depth,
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
        outbox = connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table'
              AND name = '_telemetry_postgres_primary_outbox'
            """
        ).fetchone()
    assert row == (sample.timestamp.isoformat(),)
    assert outbox is None


def test_invalid_write_backend_fails_before_opening_sqlite(tmp_path, monkeypatch):
    database_path = tmp_path / "invalid.db"
    monkeypatch.setenv(WRITE_BACKEND_ENV, "invalid")

    with pytest.raises(
        ValueError,
        match=f"{WRITE_BACKEND_ENV} must be 'sqlite', 'postgres', or "
        "'postgres-primary'",
    ):
        with sqlite_write_connection(database_path):
            pytest.fail("invalid backend must be rejected before yielding")

    assert not database_path.exists()


def _insert_primary_test_sample(connection, timestamp: str) -> None:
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


def _prepare_primary_sqlite_only(database_path, monkeypatch):
    initialize_database(database_path)
    monkeypatch.setenv(WRITE_BACKEND_ENV, "postgres-primary")
    monkeypatch.setenv(WRITE_MIRROR_ENV, "off")
    monkeypatch.setenv(POSTGRES_SCHEMA_ENV, "primary_sqlite_test")
    monkeypatch.setenv(POSTGRES_DSN_ENV, "postgresql://test:fake@127.0.0.1:1/missing")
    monkeypatch.setattr(
        "telemetry.postgres_mirror._reconcile_sqlite_from_postgres",
        lambda _path: None,
    )
    monkeypatch.setattr(
        "telemetry.postgres_mirror._ensure_primary_worker",
        lambda _path: None,
    )


def test_postgres_primary_commits_pg_before_sqlite(tmp_path, monkeypatch):
    database_path = tmp_path / "primary-order.sqlite3"
    _prepare_primary_sqlite_only(database_path, monkeypatch)
    observed = []

    def postgres_commit(payload, _schema, _dsn=None):
        with sqlite3.connect(database_path) as connection:
            observed.append(
                connection.execute(
                    "SELECT COUNT(*) FROM telemetry_samples"
                ).fetchone()[0]
            )
        observed.append(sum(len(data["rows"]) for data in payload.values()))

    monkeypatch.setattr("telemetry.postgres_mirror._apply_payload", postgres_commit)
    with sqlite_write_connection(database_path) as connection:
        _insert_primary_test_sample(connection, "2026-12-01T10:00:00+00:00")

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone() == (1,)
    assert observed == [0, 1]
    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM _telemetry_postgres_primary_outbox WHERE id > 0"
        ).fetchone() == (0,)


def test_postgres_primary_outage_uses_durable_outbox_and_health_is_degraded(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "primary-outage.sqlite3"
    _prepare_primary_sqlite_only(database_path, monkeypatch)

    started = time.monotonic()
    with sqlite_write_connection(database_path) as connection:
        _insert_primary_test_sample(connection, "2026-12-01T10:00:00+00:00")
    assert time.monotonic() - started < 1.5

    assert postgres_primary_outbox_depth(database_path) == 1
    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone() == (1,)
    monkeypatch.setenv("TELEMETRY_READ_BACKEND", "sqlite")
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "1")
    with TestClient(create_app(database_path)) as client:
        health = client.get("/api/health").json()
    assert health["write_mode"] == "postgres-primary"
    assert health["outbox_depth"] == 1
    assert health["degraded"] is True
    assert health["status"] == "degraded"


def test_postgres_primary_supports_explicit_immediate_transactions(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "primary-immediate.sqlite3"
    _prepare_primary_sqlite_only(database_path, monkeypatch)
    from telemetry.storage import poll_demo_injection, poll_metric_demo_injection

    sample_time = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    assert poll_demo_injection(database_path) is None
    assert poll_metric_demo_injection(database_path, sample_time) is None


def test_postgres_primary_keeps_outbox_order_until_drain(tmp_path, monkeypatch):
    database_path = tmp_path / "primary-ordering.sqlite3"
    _prepare_primary_sqlite_only(database_path, monkeypatch)
    attempted = []

    def fail_first(payload, _schema, _dsn=None):
        attempted.append(payload)
        raise TimeoutError("PostgreSQL unavailable")

    monkeypatch.setattr("telemetry.postgres_mirror._apply_payload", fail_first)
    with sqlite_write_connection(database_path) as connection:
        _insert_primary_test_sample(connection, "2026-12-01T10:00:00+00:00")
    with sqlite_write_connection(database_path) as connection:
        _insert_primary_test_sample(connection, "2026-12-01T10:00:01+00:00")
    assert len(attempted) == 1
    assert postgres_primary_outbox_depth(database_path) == 2

    drained = []
    monkeypatch.setattr(
        "telemetry.postgres_mirror._apply_payload",
        lambda payload, _schema, _dsn=None: drained.append(
            next(iter(payload.values()))["rows"][0][0]
        ),
    )
    from telemetry.postgres_mirror import _drain_one_primary_transaction

    assert _drain_one_primary_transaction(database_path)
    assert _drain_one_primary_transaction(database_path)
    assert not _drain_one_primary_transaction(database_path)
    assert drained == [
        "2026-12-01T10:00:00+00:00",
        "2026-12-01T10:00:01+00:00",
    ]
    assert postgres_primary_outbox_depth(database_path) == 0


def test_postgres_primary_outbox_cap_coalesces_to_full_resync(tmp_path, monkeypatch):
    database_path = tmp_path / "primary-cap.sqlite3"
    _prepare_primary_sqlite_only(database_path, monkeypatch)
    monkeypatch.setattr("telemetry.postgres_mirror.PRIMARY_OUTBOX_CAP", 1)
    monkeypatch.setattr(
        "telemetry.postgres_mirror._apply_payload",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            TimeoutError("PostgreSQL unavailable")
        ),
    )
    for index in range(3):
        with sqlite_write_connection(database_path) as connection:
            _insert_primary_test_sample(
                connection, f"2026-12-01T10:00:0{index}+00:00"
            )

    assert postgres_primary_outbox_depth(database_path) == 1
    with sqlite3.connect(database_path) as connection:
        marker = connection.execute(
            """
            SELECT full_resync, generation
            FROM _telemetry_postgres_primary_outbox
            WHERE id > 0
            """
        ).fetchone()
    assert marker == (1, 2)


def _prepare_postgres_primary_integration(tmp_path, monkeypatch):
    dsn = os.environ[POSTGRES_DSN_ENV]
    database_path = tmp_path / "postgres-primary-integration.sqlite3"
    schema = f"primary_integration_{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv(WRITE_BACKEND_ENV, "sqlite")
    monkeypatch.setenv(WRITE_MIRROR_ENV, "off")
    initialize_simulation_database(database_path, 60)
    copy_database(database_path, schema, dsn)
    monkeypatch.setenv(WRITE_BACKEND_ENV, "postgres-primary")
    monkeypatch.setenv(POSTGRES_SCHEMA_ENV, schema)
    monkeypatch.setattr(
        "telemetry.postgres_mirror._ensure_primary_worker",
        lambda _path: None,
    )
    return database_path, schema, dsn


@pytest.mark.skipif(
    not os.environ.get(POSTGRES_DSN_ENV),
    reason=f"PostgreSQL integration test needs {POSTGRES_DSN_ENV}",
)
def test_postgres_primary_sample_alert_atomicity_and_pg_first_order(
    tmp_path, monkeypatch
):
    database_path, schema, dsn = _prepare_postgres_primary_integration(
        tmp_path, monkeypatch
    )
    import telemetry.postgres_mirror as postgres_mirror

    original_apply = postgres_mirror._apply_payload
    observed_sqlite_rows = []

    def apply_before_sqlite_commit(payload, selected_schema, selected_dsn=None):
        original_apply(payload, selected_schema, selected_dsn)
        with sqlite3.connect(database_path) as connection:
            observed_sqlite_rows.append(
                connection.execute(
                    "SELECT COUNT(*) FROM telemetry_samples"
                ).fetchone()[0]
            )

    monkeypatch.setattr(postgres_mirror, "_apply_payload", apply_before_sqlite_commit)
    try:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                f"""
                CREATE FUNCTION "{schema}".reject_primary_test_alert()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'injected alert failure';
                END;
                $$
                """
            )
            connection.execute(
                f"""
                CREATE TRIGGER reject_primary_test_alert
                BEFORE INSERT ON "{schema}".anomaly_events
                FOR EACH ROW EXECUTE FUNCTION
                    "{schema}".reject_primary_test_alert()
                """
            )

        with sqlite_write_connection(database_path) as connection:
            _insert_primary_test_sample(connection, "2026-12-01T10:01:00+00:00")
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
                (
                    "2026-12-01T10:01:00+00:00",
                    "2026-12-01T10:01:00+00:00",
                ),
            )

        with psycopg.connect(dsn) as connection:
            assert connection.execute(
                f'SELECT COUNT(*) FROM "{schema}".telemetry_samples'
            ).fetchone() == (0,)
            assert connection.execute(
                f'SELECT COUNT(*) FROM "{schema}".anomaly_events'
            ).fetchone() == (0,)
            connection.execute(
                f'DROP TRIGGER reject_primary_test_alert ON "{schema}".anomaly_events'
            )
            connection.execute(
                f'DROP FUNCTION "{schema}".reject_primary_test_alert()'
            )

        assert postgres_primary_outbox_depth(database_path) == 2
        assert _drain_one_primary_transaction(database_path)
        assert postgres_primary_outbox_depth(database_path) == 0

        observed_sqlite_rows.clear()
        with sqlite_write_connection(database_path) as connection:
            _insert_primary_test_sample(connection, "2026-12-01T10:01:01+00:00")
        assert observed_sqlite_rows == [1]
        report = verify_copy(database_path, schema, dsn)
        assert report.ok, report.differences
        assert report.tables["telemetry_samples"].row_count == 2
        assert report.tables["anomaly_events"].row_count == 1
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@pytest.mark.skipif(
    not os.environ.get(POSTGRES_DSN_ENV),
    reason=f"PostgreSQL integration test needs {POSTGRES_DSN_ENV}",
)
def test_postgres_primary_outage_recovery_and_idempotent_replay(
    tmp_path, monkeypatch
):
    database_path, schema, dsn = _prepare_postgres_primary_integration(
        tmp_path, monkeypatch
    )
    from telemetry.postgres_mirror import (
        _apply_payload,
        _payload_from_keys,
    )

    try:
        import telemetry.postgres_mirror as postgres_mirror

        postgres_mirror._ensure_primary_runtime(database_path)
        monkeypatch.setenv(
            POSTGRES_DSN_ENV, "postgresql://test:fake@127.0.0.1:1/unavailable"
        )
        with sqlite_write_connection(database_path) as connection:
            _insert_primary_test_sample(connection, "2026-12-01T10:02:00+00:00")
        assert postgres_primary_outbox_depth(database_path) == 1
        with sqlite3.connect(database_path) as connection:
            records = connection.execute(
                """
                SELECT table_name, primary_key_json
                FROM _telemetry_postgres_primary_outbox
                WHERE id > 0 AND full_resync = 0
                """
            ).fetchall()
            payload = _payload_from_keys(connection, records)

        monkeypatch.setenv(POSTGRES_DSN_ENV, dsn)
        assert _drain_one_primary_transaction(database_path)
        _apply_payload(payload, schema, dsn)
        _apply_payload(payload, schema, dsn)
        report = verify_copy(database_path, schema, dsn)
        assert report.ok, report.differences
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@pytest.mark.skipif(
    not os.environ.get(POSTGRES_DSN_ENV),
    reason=f"PostgreSQL integration test needs {POSTGRES_DSN_ENV}",
)
def test_postgres_primary_crash_between_commits_is_reconciled(
    tmp_path, monkeypatch
):
    database_path, schema, dsn = _prepare_postgres_primary_integration(
        tmp_path, monkeypatch
    )
    import telemetry.postgres_mirror as postgres_mirror

    original_commit = postgres_mirror._commit_primary_sqlite
    try:
        postgres_mirror._ensure_primary_runtime(database_path)

        def simulate_process_crash(_connection):
            raise KeyboardInterrupt("simulated crash after PostgreSQL commit")

        monkeypatch.setattr(
            postgres_mirror, "_commit_primary_sqlite", simulate_process_crash
        )
        with pytest.raises(KeyboardInterrupt, match="simulated crash"):
            with sqlite_write_connection(database_path) as connection:
                _insert_primary_test_sample(
                    connection, "2026-12-01T10:03:00+00:00"
                )
        with psycopg.connect(dsn) as connection:
            assert connection.execute(
                f'SELECT COUNT(*) FROM "{schema}".telemetry_samples'
            ).fetchone() == (1,)
        with sqlite3.connect(database_path) as connection:
            assert connection.execute(
                "SELECT COUNT(*) FROM telemetry_samples"
            ).fetchone() == (0,)

        with postgres_mirror._primary_lock:
            postgres_mirror._primary_recovered.discard(database_path.resolve())
        monkeypatch.setattr(postgres_mirror, "_commit_primary_sqlite", original_commit)
        with sqlite_write_connection(database_path):
            pass
        with sqlite3.connect(database_path) as connection:
            assert connection.execute(
                "SELECT COUNT(*) FROM telemetry_samples"
            ).fetchone() == (1,)
        assert verify_copy(database_path, schema, dsn).ok
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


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
