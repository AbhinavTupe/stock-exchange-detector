"""Optional, asynchronous SQLite-to-PostgreSQL write mirror."""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import queue
import sqlite3
import threading
from typing import Iterator, Sequence

import psycopg
from psycopg import sql

from telemetry.postgres_copy import (
    DEFAULT_SCHEMA,
    POSTGRES_DSN_ENV,
    _validate_schema_name,
)

WRITE_MIRROR_ENV = "TELEMETRY_WRITE_MIRROR"
WRITE_BACKEND_ENV = "TELEMETRY_WRITE_BACKEND"
POSTGRES_SCHEMA_ENV = "TELEMETRY_POSTGRES_SCHEMA"
_QUEUE_SIZE = 128
_BATCH_SIZE = 500
_CONNECT_TIMEOUT_SECONDS = 1
_STATEMENT_TIMEOUT_MS = 1000
_LOGGER = logging.getLogger(__name__)
_queue: queue.Queue[Path] = queue.Queue(maxsize=_QUEUE_SIZE)
_queue_lock = threading.Lock()
_pending_requests: dict[Path, set[str]] = {}
_counter_lock = threading.Lock()
_position_lock = threading.Lock()
_failure_count = 0
_worker_started = False
_telemetry_positions: dict[tuple[str, str], str | None] = {}


@dataclass(frozen=True)
class _MirrorRequest:
    database_path: Path
    tables: frozenset[str]


def write_mirror_mode() -> str:
    mode = os.environ.get(WRITE_MIRROR_ENV, "off").strip().lower()
    if mode not in {"off", "postgres"}:
        raise ValueError(f"{WRITE_MIRROR_ENV} must be 'off' or 'postgres'.")
    return mode


def write_backend_mode() -> str:
    mode = os.environ.get(WRITE_BACKEND_ENV, "sqlite").strip().lower()
    if mode not in {"sqlite", "postgres"}:
        raise ValueError(f"{WRITE_BACKEND_ENV} must be 'sqlite' or 'postgres'.")
    return mode


def postgres_write_enabled() -> bool:
    backend = write_backend_mode()
    mirror = write_mirror_mode()
    return backend == "postgres" or mirror == "postgres"


def postgres_mirror_failure_count() -> int:
    with _counter_lock:
        return _failure_count


def _record_failure(reason: str, *, log: bool = True) -> None:
    global _failure_count
    with _counter_lock:
        _failure_count += 1
    if log:
        _LOGGER.warning("PostgreSQL write mirror failure: %s", reason)


def _excluded_sidecar(path: Path) -> bool:
    return path.name.endswith(
        (".experimental-shadow.sqlite3", ".phase11_18-live.sqlite3")
    )


def _record_write(
    tables: set[str],
    action: int,
    table: str | None,
    _column: str | None,
    _database: str | None,
    _source: str | None,
) -> int:
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        if table is not None:
            tables.add(table)
    return sqlite3.SQLITE_OK


@contextmanager
def sqlite_write_connection(
    database_path: str | Path, *, timeout: float = 5.0
) -> Iterator[sqlite3.Connection]:
    """Commit SQLite first, then enqueue changed tables without waiting on PostgreSQL."""
    postgres_enabled = postgres_write_enabled()
    path = Path(database_path)
    connection = sqlite3.connect(path, timeout=timeout)
    changed_tables: set[str] = set()
    if postgres_enabled and not _excluded_sidecar(path):
        connection.set_authorizer(
            lambda action, table, column, database, source: _record_write(
                changed_tables, action, table, column, database, source
            )
        )
    try:
        with connection:
            yield connection
    except BaseException:
        raise
    else:
        if changed_tables:
            _enqueue(path, changed_tables)
    finally:
        connection.close()


def _enqueue(database_path: Path, tables: set[str]) -> None:
    global _worker_started
    path = database_path.resolve()
    with _queue_lock:
        pending = _pending_requests.get(path)
        if pending is not None:
            pending.update(tables)
            return
        if not _worker_started:
            thread = threading.Thread(
                target=_mirror_worker,
                name="postgres-write-mirror",
                daemon=True,
            )
            thread.start()
            _worker_started = True
        try:
            _queue.put_nowait(path)
        except queue.Full:
            _record_failure("bounded queue is full; run PostgreSQL backfill", log=False)
            return
        _pending_requests[path] = set(tables)


def _mirror_worker() -> None:
    while True:
        database_path = _queue.get()
        with _queue_lock:
            tables = frozenset(_pending_requests.pop(database_path, set()))
        try:
            _mirror_request(_MirrorRequest(database_path, tables))
        except Exception as error:
            _record_failure(type(error).__name__)
        finally:
            _queue.task_done()


def _quoted_sqlite_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _table_metadata(
    connection: sqlite3.Connection, table: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    info = connection.execute(
        f"PRAGMA table_info({_quoted_sqlite_identifier(table)})"
    ).fetchall()
    columns = tuple(row[1] for row in info)
    primary_key = tuple(
        row[1] for row in sorted(info, key=lambda row: row[5]) if row[5] > 0
    )
    if not columns or not primary_key:
        raise ValueError(f"Cannot mirror table {table!r} without a primary key.")
    return columns, primary_key


def _upsert_statement(
    schema: str,
    table: str,
    columns: Sequence[str],
    primary_key: Sequence[str],
) -> sql.Composed:
    updates = [column for column in columns if column not in primary_key]
    statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(schema, table),
        sql.SQL(", ").join(sql.Identifier(column) for column in columns),
        sql.SQL(", ").join(sql.Placeholder() for _ in columns),
    )
    if updates:
        return statement + sql.SQL(" ON CONFLICT ({}) DO UPDATE SET {}").format(
            sql.SQL(", ").join(sql.Identifier(column) for column in primary_key),
            sql.SQL(", ").join(
                sql.SQL("{} = EXCLUDED.{}").format(
                    sql.Identifier(column), sql.Identifier(column)
                )
                for column in updates
            ),
        )
    return statement + sql.SQL(" ON CONFLICT ({}) DO NOTHING").format(
        sql.SQL(", ").join(sql.Identifier(column) for column in primary_key)
    )


def _mirror_request(request: _MirrorRequest) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        raise ValueError(f"{POSTGRES_DSN_ENV} is not configured.")
    schema = os.environ.get(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA)
    _validate_schema_name(schema)
    with closing(
        sqlite3.connect(
            request.database_path, timeout=_CONNECT_TIMEOUT_SECONDS
        )
    ) as sqlite_connection:
        tables = {
            row[0]
            for row in sqlite_connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        selected = sorted(request.tables.intersection(tables))
        with psycopg.connect(
            dsn,
            connect_timeout=_CONNECT_TIMEOUT_SECONDS,
            options=f"-c statement_timeout={_STATEMENT_TIMEOUT_MS}",
        ) as postgres_connection:
            position_updates: dict[tuple[str, str], str] = {}
            with postgres_connection.transaction():
                for table in selected:
                    last_timestamp = _mirror_table(
                        sqlite_connection, postgres_connection, schema, table,
                        request.database_path,
                    )
                    if last_timestamp is not None:
                        position_updates[
                            (str(request.database_path.resolve()), table)
                        ] = last_timestamp
            with _position_lock:
                _telemetry_positions.update(position_updates)


def _mirror_table(
    sqlite_connection: sqlite3.Connection,
    postgres_connection: psycopg.Connection,
    schema: str,
    table: str,
    database_path: Path,
) -> str | None:
    columns, primary_key = _table_metadata(sqlite_connection, table)
    key = (str(database_path.resolve()), table)
    telemetry_sample_table = table == "telemetry_samples" and primary_key == (
        "timestamp_utc",
    )
    with postgres_connection.cursor() as cursor:
        if telemetry_sample_table:
            with _position_lock:
                position = _telemetry_positions.get(key)
            if position is None:
                cursor.execute(
                    sql.SQL("SELECT MAX({}) FROM {}").format(
                        sql.Identifier("timestamp_utc"),
                        sql.Identifier(schema, table),
                    )
                )
                position = cursor.fetchone()[0]
                with _position_lock:
                    _telemetry_positions[key] = position
            query = (
                "SELECT "
                + ", ".join(_quoted_sqlite_identifier(column) for column in columns)
                + " FROM "
                + _quoted_sqlite_identifier(table)
                + " WHERE timestamp_utc > ? ORDER BY timestamp_utc"
            )
            source_cursor = sqlite_connection.execute(query, (position or "",))
        else:
            query = (
                "SELECT "
                + ", ".join(_quoted_sqlite_identifier(column) for column in columns)
                + " FROM "
                + _quoted_sqlite_identifier(table)
            )
            source_cursor = sqlite_connection.execute(query)

        statement = _upsert_statement(schema, table, columns, primary_key)
        last_timestamp: str | None = None
        while rows := source_cursor.fetchmany(_BATCH_SIZE):
            cursor.executemany(statement, rows)
            if telemetry_sample_table:
                last_timestamp = rows[-1][columns.index("timestamp_utc")]
    return last_timestamp if telemetry_sample_table else None


def reset_telemetry_position(database_path: str | Path) -> None:
    resolved = str(Path(database_path).resolve())
    with _position_lock:
        for key in tuple(_telemetry_positions):
            if key[0] == resolved:
                del _telemetry_positions[key]
