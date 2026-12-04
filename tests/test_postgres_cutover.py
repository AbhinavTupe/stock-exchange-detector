from __future__ import annotations

import hashlib
import os
import sqlite3

from fastapi.testclient import TestClient
import psycopg

from telemetry import config
from telemetry import postgres_cutover
from telemetry.api import create_app
from telemetry.postgres_mirror import WRITE_BACKEND_ENV


def test_profile_writer_uses_modes_and_never_stores_dsn(tmp_path):
    profile = tmp_path / ".env.postgres"

    postgres_cutover.write_profile(
        profile,
        read_backend="postgres",
        write_mirror="postgres",
        schema="stage4_test",
    )

    contents = profile.read_text(encoding="utf-8")
    assert "TELEMETRY_READ_BACKEND=postgres" in contents
    assert "TELEMETRY_WRITE_MIRROR=postgres" in contents
    assert f"{WRITE_BACKEND_ENV}=sqlite" in contents
    assert "TELEMETRY_POSTGRES_SCHEMA=stage4_test" in contents
    assert "TELEMETRY_POSTGRES_DSN" in contents
    assert "postgresql://" not in contents


def test_enable_refuses_profile_when_readiness_check_fails(tmp_path, monkeypatch):
    profile = tmp_path / ".env.postgres"
    monkeypatch.setattr(postgres_cutover, "backfill_database", lambda *args: None)
    monkeypatch.setattr(
        postgres_cutover,
        "check_readiness",
        lambda *args, **kwargs: {"passed": False, "parity": {"status": "FAILED"}},
    )

    report = postgres_cutover.enable_cutover(
        tmp_path / "source.sqlite3",
        "stage4_test",
        "environment-only-test-value",
        profile,
    )

    assert report["passed"] is False
    assert not profile.exists()


def test_enable_profile_uses_postgres_write_backend_after_readiness(
    tmp_path, monkeypatch
):
    profile = tmp_path / ".env.postgres"
    monkeypatch.setattr(postgres_cutover, "backfill_database", lambda *args: None)
    monkeypatch.setattr(
        postgres_cutover,
        "check_readiness",
        lambda *args, **kwargs: {"passed": True},
    )

    report = postgres_cutover.enable_cutover(
        tmp_path / "source.sqlite3",
        "stage4_test",
        "environment-only-test-value",
        profile,
    )

    assert report["passed"] is True
    contents = profile.read_text(encoding="utf-8")
    assert "TELEMETRY_READ_BACKEND=postgres" in contents
    assert "TELEMETRY_WRITE_MIRROR=off" in contents
    assert f"{WRITE_BACKEND_ENV}=postgres-primary" in contents


def test_readiness_failure_is_redacted_and_does_not_modify_sqlite(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute(
            "CREATE TABLE telemetry_samples (timestamp_utc TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO telemetry_samples VALUES (?)",
            ("2026-12-01T12:00:00+00:00",),
        )
    before = hashlib.sha256(source.read_bytes()).digest()
    dsn = "postgresql://user:secret@db.example/test"

    def postgres_unavailable(connection_string):
        raise psycopg.OperationalError(f"connection failed for {connection_string}")

    monkeypatch.setattr(psycopg, "connect", postgres_unavailable)
    report = postgres_cutover.check_readiness(
        source,
        "stage4_test",
        dsn,
        api_url="http://127.0.0.1:1/api/health",
    )

    assert report["passed"] is False
    assert report["tables"]["telemetry_samples"] == {
        "sqlite": 1,
        "postgres": None,
    }
    assert dsn not in report["error"]
    assert hashlib.sha256(source.read_bytes()).digest() == before


def test_rollback_writes_sqlite_profile_without_postgres(tmp_path, monkeypatch, capsys):
    profile = tmp_path / ".env.postgres"
    source = tmp_path / "source.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.execute(
            """
            CREATE TABLE _telemetry_postgres_primary_outbox (
                id INTEGER PRIMARY KEY,
                transaction_id TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO _telemetry_postgres_primary_outbox VALUES (1, 'pending')"
        )

    def postgres_must_not_be_touched(*args, **kwargs):
        raise AssertionError("rollback must not connect to PostgreSQL")

    monkeypatch.setattr(postgres_cutover.psycopg, "connect", postgres_must_not_be_touched)
    monkeypatch.delenv("TELEMETRY_POSTGRES_DSN", raising=False)
    monkeypatch.setattr(
        "sys.argv",
        [
            "postgres_cutover",
            "rollback",
            "--profile",
            str(profile),
            "--source",
            str(source),
        ],
    )

    assert postgres_cutover.main() == 0
    captured = capsys.readouterr()
    assert "pending (1 entries)" in captured.out
    contents = profile.read_text(encoding="utf-8")
    assert "TELEMETRY_READ_BACKEND=sqlite" in contents
    assert "TELEMETRY_WRITE_MIRROR=off" in contents
    assert f"{WRITE_BACKEND_ENV}=sqlite" in contents


def test_config_loads_profile_but_preserves_process_environment(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.delenv("TELEMETRY_READ_BACKEND", raising=False)
    monkeypatch.delenv("TELEMETRY_WRITE_MIRROR", raising=False)
    monkeypatch.delenv("TELEMETRY_PROFILE_FILE", raising=False)
    original_modes = {
        key: os.environ.get(key)
        for key in (
            "TELEMETRY_READ_BACKEND",
            "TELEMETRY_WRITE_MIRROR",
            WRITE_BACKEND_ENV,
        )
    }
    (tmp_path / ".env.postgres").write_text(
        "TELEMETRY_READ_BACKEND=postgres\n"
        "TELEMETRY_WRITE_MIRROR=postgres\n"
        f"{WRITE_BACKEND_ENV}=postgres\n",
        encoding="utf-8",
    )

    config._load_profile()
    assert os.environ["TELEMETRY_READ_BACKEND"] == "postgres"
    assert os.environ["TELEMETRY_WRITE_MIRROR"] == "postgres"
    assert os.environ[WRITE_BACKEND_ENV] == "postgres"
    for key, value in original_modes.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def test_config_profile_is_noop_without_file_or_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.delenv("TELEMETRY_READ_BACKEND", raising=False)
    monkeypatch.delenv("TELEMETRY_WRITE_MIRROR", raising=False)
    monkeypatch.delenv(WRITE_BACKEND_ENV, raising=False)
    monkeypatch.delenv("TELEMETRY_PROFILE_FILE", raising=False)

    config._load_profile()

    assert not (tmp_path / ".env.postgres").exists()
    assert "TELEMETRY_READ_BACKEND" not in os.environ
    assert "TELEMETRY_WRITE_MIRROR" not in os.environ
    assert WRITE_BACKEND_ENV not in os.environ


def test_process_environment_overrides_profile(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.delenv("TELEMETRY_PROFILE_FILE", raising=False)
    monkeypatch.setenv("TELEMETRY_READ_BACKEND", "sqlite")
    monkeypatch.setenv("TELEMETRY_WRITE_MIRROR", "off")
    monkeypatch.setenv(WRITE_BACKEND_ENV, "sqlite")
    (tmp_path / ".env.postgres").write_text(
        "TELEMETRY_READ_BACKEND=postgres\n"
        "TELEMETRY_WRITE_MIRROR=postgres\n"
        f"{WRITE_BACKEND_ENV}=postgres\n",
        encoding="utf-8",
    )

    config._load_profile()

    assert os.environ["TELEMETRY_READ_BACKEND"] == "sqlite"
    assert os.environ["TELEMETRY_WRITE_MIRROR"] == "off"
    assert os.environ[WRITE_BACKEND_ENV] == "sqlite"


def test_postgres_read_failure_returns_clear_503(tmp_path, monkeypatch):
    database_path = tmp_path / "api.sqlite3"
    with sqlite3.connect(database_path):
        pass
    monkeypatch.setenv("TELEMETRY_READ_BACKEND", "postgres")
    monkeypatch.setenv(
        "TELEMETRY_POSTGRES_DSN",
        "postgresql://test:fake@127.0.0.1:1/unavailable",
    )
    monkeypatch.setenv("TELEMETRY_WRITE_MIRROR", "off")
    monkeypatch.setenv("TELEMETRY_POSTGRES_SCHEMA", "stage4_api_test")
    monkeypatch.delenv("TELEMETRY_PROFILE_FILE", raising=False)

    def postgres_unavailable(*args, **kwargs):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(psycopg, "connect", postgres_unavailable)

    with TestClient(create_app(database_path)) as client:
        response = client.get("/api/telemetry")

    assert response.status_code == 503
    assert (
        "PostgreSQL telemetry database could not be read"
        in response.json()["detail"]
    )
