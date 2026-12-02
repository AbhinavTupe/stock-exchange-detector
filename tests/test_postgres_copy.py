from __future__ import annotations

import hashlib
import os
import sqlite3
import uuid

import psycopg
import pytest
from psycopg import sql

from telemetry.postgres_copy import (
    POSTGRES_DSN_ENV,
    _postgres_create_table,
    _load_tables,
    _validate_schema_name,
    copy_database,
    open_sqlite_source,
)
from telemetry.postgres_verify import _MultisetChecksum, verify_copy


@pytest.fixture
def sqlite_source(tmp_path):
    source = tmp_path / "source.sqlite3"
    with sqlite3.connect(source) as connection:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE parent (
                parent_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                created_at_utc TEXT NOT NULL
                    CHECK (created_at_utc <> '')
            );
            CREATE TABLE child (
                child_id TEXT PRIMARY KEY,
                parent_id INTEGER NOT NULL REFERENCES parent(parent_id),
                value REAL NOT NULL CHECK (value >= 0),
                observed_at_utc TEXT NOT NULL
            );
            CREATE INDEX child_observed_at_idx ON child(observed_at_utc);
            INSERT INTO parent VALUES (
                7, 'demo', '2026-12-01T12:34:56.123456+00:00'
            );
            INSERT INTO child VALUES (
                'c-1', 7, 42.5, '2026-12-01T12:35:00.000000+00:00'
            );
            """
        )
    return source


def test_source_is_read_only_and_remains_unchanged(sqlite_source):
    before = hashlib.sha256(sqlite_source.read_bytes()).digest()

    with open_sqlite_source(sqlite_source) as connection:
        assert connection.execute("SELECT COUNT(*) FROM child").fetchone() == (1,)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM child")

    assert hashlib.sha256(sqlite_source.read_bytes()).digest() == before


def test_hot_journal_is_recovered_only_from_a_temporary_copy(sqlite_source):
    journal = sqlite_source.with_name(sqlite_source.name + "-journal")
    journal.write_bytes(b"")
    before = hashlib.sha256(sqlite_source.read_bytes()).digest()

    with open_sqlite_source(sqlite_source) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert connection.execute("SELECT COUNT(*) FROM parent").fetchone() == (1,)

    assert hashlib.sha256(sqlite_source.read_bytes()).digest() == before
    assert journal.exists()


def test_postgres_table_ddl_preserves_constraints_and_maps_sqlite_types(
    sqlite_source,
):
    with open_sqlite_source(sqlite_source) as connection:
        tables = {table.name: table for table in _load_tables(connection)}

    parent_sql = _postgres_create_table(tables["parent"])
    child_sql = _postgres_create_table(tables["child"])

    assert "BIGINT PRIMARY KEY" in parent_sql
    assert "UNIQUE" in parent_sql
    assert "CHECK (created_at_utc <> '')" in parent_sql
    assert "DOUBLE PRECISION NOT NULL CHECK (value >= 0)" in child_sql
    assert "REFERENCES parent(parent_id)" in child_sql


def test_multiset_checksum_is_order_independent_and_detects_value_changes():
    first = _MultisetChecksum()
    second = _MultisetChecksum()
    changed = _MultisetChecksum()
    for value in (b"one", b"two", b"two"):
        first.add(value)
    for value in (b"two", b"one", b"two"):
        second.add(value)
    for value in (b"one", b"two", b"three"):
        changed.add(value)

    assert first.hexdigest() == second.hexdigest()
    assert first.hexdigest() != changed.hexdigest()


@pytest.mark.parametrize("schema", ["public", "pg_x", "a-b", ""])
def test_schema_name_validation_rejects_unsafe_names(schema):
    with pytest.raises(ValueError):
        _validate_schema_name(schema)


def test_schema_name_validation_accepts_stage1_identifier():
    _validate_schema_name("stage1_sqlite_copy")


@pytest.mark.skipif(
    not os.environ.get(POSTGRES_DSN_ENV),
    reason=f"PostgreSQL integration test needs {POSTGRES_DSN_ENV}",
)
def test_postgres_copy_refusal_replace_and_verification(sqlite_source):
    dsn = os.environ[POSTGRES_DSN_ENV]
    schema = f"stage1_test_{uuid.uuid4().hex[:12]}"
    try:
        with psycopg.connect(dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
                cursor.execute(
                    sql.SQL("CREATE TABLE {}.existing (id integer)").format(
                        sql.Identifier(schema)
                    )
                )

        with pytest.raises(ValueError, match="not empty"):
            copy_database(sqlite_source, schema, dsn)

        result = copy_database(sqlite_source, schema, dsn, replace=True, batch_size=1)
        report = verify_copy(sqlite_source, schema, dsn)

        assert result.table_rows == {"parent": 1, "child": 1}
        assert report.ok, report.differences
        assert report.tables["parent"].timestamp_ranges["created_at_utc"] == (
            "2026-12-01T12:34:56.123456+00:00",
            "2026-12-01T12:34:56.123456+00:00",
        )
    finally:
        with psycopg.connect(dsn) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,)
                )
                if cursor.fetchone():
                    cursor.execute(
                        sql.SQL("DROP SCHEMA {} CASCADE").format(
                            sql.Identifier(schema)
                        )
                    )
