"""SQLite-first mirror and opt-in PostgreSQL-primary write coordination."""

from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import queue
import sqlite3
import threading
import time
from typing import Iterator, Sequence
import uuid

import psycopg
from psycopg import sql

from telemetry.postgres_copy import (
    DEFAULT_SCHEMA,
    POSTGRES_DSN_ENV,
    _copy_order,
    _load_tables,
    _validate_schema_name,
)

WRITE_MIRROR_ENV = "TELEMETRY_WRITE_MIRROR"
WRITE_BACKEND_ENV = "TELEMETRY_WRITE_BACKEND"
POSTGRES_SCHEMA_ENV = "TELEMETRY_POSTGRES_SCHEMA"
_QUEUE_SIZE = 128
_BATCH_SIZE = 500
_CONNECT_TIMEOUT_SECONDS = 1
_STATEMENT_TIMEOUT_MS = 1000
PRIMARY_WRITE_TIMEOUT_SECONDS = 0.5
PRIMARY_WRITE_TIMEOUT_MS = 500
PRIMARY_OUTBOX_CAP = 10000
PRIMARY_BATCH_SIZE = 500
PRIMARY_OUTBOX_TABLE = "_telemetry_postgres_primary_outbox"
PRIMARY_TRIGGER_PREFIX = "_telemetry_primary_"
_LOGGER = logging.getLogger(__name__)
_queue: queue.Queue[Path] = queue.Queue(maxsize=_QUEUE_SIZE)
_queue_lock = threading.Lock()
_pending_requests: dict[Path, set[str]] = {}
_counter_lock = threading.Lock()
_position_lock = threading.Lock()
_failure_count = 0
_worker_started = False
_telemetry_positions: dict[tuple[str, str], str | None] = {}
_primary_lock = threading.Lock()
_primary_workers: dict[Path, tuple[threading.Thread, threading.Event]] = {}
_primary_recovered: set[Path] = set()
_primary_needs_reconciliation: set[Path] = set()
_primary_degraded_paths: set[Path] = set()
_primary_outbox_ready: set[Path] = set()
_primary_trigger_tables: dict[Path, set[str]] = {}
_primary_trigger_checked_paths: set[Path] = set()
_primary_failure_count = 0
_primary_sqlite_commit_failures = 0
_primary_sqlite_repair_failures = 0
_primary_thread_runtime = threading.local()


@dataclass
class _PrimaryThreadRuntime:
    runner: asyncio.Runner
    dsn: str
    connection: psycopg.AsyncConnection | None = None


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
    if mode not in {"sqlite", "postgres", "postgres-primary"}:
        raise ValueError(
            f"{WRITE_BACKEND_ENV} must be 'sqlite', 'postgres', or "
            "'postgres-primary'."
        )
    return mode


def postgres_write_enabled() -> bool:
    backend = write_backend_mode()
    mirror = write_mirror_mode()
    return backend == "postgres" or mirror == "postgres"


def postgres_primary_failure_count() -> int:
    with _primary_lock:
        return _primary_failure_count


def postgres_primary_sqlite_commit_failures() -> int:
    with _primary_lock:
        return _primary_sqlite_commit_failures


def postgres_primary_sqlite_repair_failures() -> int:
    with _primary_lock:
        return _primary_sqlite_repair_failures


def postgres_primary_outbox_depth(database_path: str | Path) -> int:
    path = Path(database_path)
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(path, timeout=1)) as connection:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (PRIMARY_OUTBOX_TABLE,),
        ).fetchone()
        if exists is None:
            return 0
        return int(
            connection.execute(
                f"""
                SELECT COUNT(*) FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                WHERE id > 0
                """
            ).fetchone()[0]
        )


def postgres_primary_degraded(database_path: str | Path) -> bool:
    try:
        depth = postgres_primary_outbox_depth(database_path)
    except sqlite3.Error:
        return True
    with _primary_lock:
        path_degraded = Path(database_path).resolve() in _primary_degraded_paths
        repair_failed = _primary_sqlite_repair_failures > 0
    return bool(depth or path_degraded or repair_failed)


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


def _record_primary_failure(
    error: Exception, path: Path | None = None, *, log: bool = True
) -> None:
    global _primary_failure_count
    with _primary_lock:
        _primary_failure_count += 1
        if path is not None:
            _primary_degraded_paths.add(path.resolve())
    if log:
        _LOGGER.warning(
            "PostgreSQL-primary write failed; SQLite outbox will retain the "
            "transaction (%s).",
            type(error).__name__,
        )


def _ensure_primary_outbox(path: Path) -> None:
    resolved = path.resolve()
    with _primary_lock:
        if resolved in _primary_outbox_ready:
            return
    with closing(sqlite3.connect(path, timeout=5)) as connection:
        with connection:
            connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS
                {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)} (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    transaction_id TEXT NOT NULL,
                    table_name TEXT NOT NULL,
                    primary_key_json TEXT NOT NULL,
                    full_resync INTEGER NOT NULL DEFAULT 0,
                    generation INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            connection.execute(
                f"""
                CREATE INDEX IF NOT EXISTS
                {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE + '_transaction_idx')}
                ON {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                   (transaction_id, id)
                """
            )
            connection.execute(
                f"""
                INSERT OR IGNORE INTO {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                    (id, transaction_id, table_name, primary_key_json)
                VALUES (0, '', '__context__', '[]')
                """
            )
    with _primary_lock:
        _primary_outbox_ready.add(resolved)


def _decode_sqlite_values(value: str) -> tuple[object, ...]:
    decoded = json.loads(value)
    if not isinstance(decoded, list):
        raise ValueError("Invalid PostgreSQL-primary outbox key.")
    return tuple(decoded)


def _create_primary_triggers(
    connection: sqlite3.Connection, database_path: Path
) -> None:
    resolved = database_path.resolve()
    tables = connection.execute(
        """
        SELECT name FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
          AND name != ?
        ORDER BY name
        """,
        (PRIMARY_OUTBOX_TABLE,),
    ).fetchall()
    with _primary_lock:
        configured = _primary_trigger_tables.setdefault(resolved, set())
    for (table,) in tables:
        if table in configured:
            continue
        info = connection.execute(
            f"PRAGMA table_info({_quoted_sqlite_identifier(table)})"
        ).fetchall()
        primary_key = tuple(
            row[1] for row in sorted(info, key=lambda row: row[5]) if row[5] > 0
        )
        if not primary_key:
            configured.add(table)
            continue
        expressions = ", ".join(
            f"NEW.{_quoted_sqlite_identifier(column)}" for column in primary_key
        )
        for action in ("INSERT", "UPDATE"):
            trigger_name = f"{PRIMARY_TRIGGER_PREFIX}{table}_{action.lower()}"
            connection.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS
                {_quoted_sqlite_identifier(trigger_name)}
                AFTER {action} ON {_quoted_sqlite_identifier(table)}
                BEGIN
                    INSERT INTO {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                        (transaction_id, table_name, primary_key_json)
                    SELECT transaction_id, '{table.replace("'", "''")}',
                           json_array({expressions})
                    FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                    WHERE id = 0 AND transaction_id != '';
                END
                """
            )
        configured.add(table)
    with _primary_lock:
        _primary_trigger_checked_paths.discard(resolved)


def _disable_primary_triggers(database_path: str | Path) -> None:
    path = Path(database_path)
    resolved = path.resolve()
    with _primary_lock:
        if resolved in _primary_trigger_checked_paths:
            return
        _primary_trigger_checked_paths.add(resolved)
    if not path.is_file():
        return
    with closing(sqlite3.connect(path, timeout=5)) as connection:
        names = [
            row[0]
            for row in connection.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'trigger' AND name LIKE ?
                """,
                (f"{PRIMARY_TRIGGER_PREFIX}%",),
            )
        ]
        if names:
            with connection:
                for name in names:
                    connection.execute(
                        f"DROP TRIGGER {_quoted_sqlite_identifier(name)}"
                    )
    with _primary_lock:
        _primary_trigger_tables.pop(resolved, None)


def _payload_from_keys(
    connection: sqlite3.Connection,
    records: Sequence[tuple[str, str]],
) -> dict[str, dict[str, object]]:
    grouped: dict[str, dict[tuple[object, ...], None]] = {}
    for table, key_json in records:
        grouped.setdefault(table, {})[_decode_sqlite_values(key_json)] = None

    payload: dict[str, dict[str, object]] = {}
    for table, key_values in grouped.items():
        columns, primary_key = _table_metadata(connection, table)
        if len(primary_key) != len(next(iter(key_values))):
            raise ValueError(f"Invalid primary key in outbox for table {table!r}.")
        where = " AND ".join(
            f"{_quoted_sqlite_identifier(column)} = ?"
            for column in primary_key
        )
        selected = ", ".join(_quoted_sqlite_identifier(column) for column in columns)
        rows: list[tuple[object, ...]] = []
        for key in key_values:
            row = connection.execute(
                f"SELECT {selected} FROM {_quoted_sqlite_identifier(table)} "
                f"WHERE {where}",
                key,
            ).fetchone()
            if row is not None:
                rows.append(tuple(row))
        payload[table] = {
            "columns": columns,
            "primary_key": primary_key,
            "rows": rows,
        }
    return payload


def _ordered_payload(
    connection: sqlite3.Connection,
    payload: dict[str, dict[str, object]],
) -> list[tuple[str, dict[str, object]]]:
    order = _copy_order(_load_tables(connection))
    rank = {table.name: index for index, table in enumerate(order)}
    return sorted(payload.items(), key=lambda item: rank.get(item[0], len(rank)))


async def _apply_payload_async(
    payload: dict[str, dict[str, object]],
    schema: str,
    runtime: _PrimaryThreadRuntime,
) -> None:
    _validate_schema_name(schema)
    connection = runtime.connection
    if connection is None or connection.closed:
        options = (
            f"-c statement_timeout={PRIMARY_WRITE_TIMEOUT_MS} "
            f"-c lock_timeout={PRIMARY_WRITE_TIMEOUT_MS}"
        )
        connection = await psycopg.AsyncConnection.connect(
            runtime.dsn, connect_timeout=1, options=options
        )
        runtime.connection = connection
    try:
        async with connection.transaction():
            for table, data in payload.items():
                columns = data["columns"]
                primary_key = data["primary_key"]
                rows = data["rows"]
                if not rows:
                    continue
                statement = _upsert_statement(
                    schema, table, columns, primary_key
                )
                async with connection.cursor() as cursor:
                    for start in range(0, len(rows), PRIMARY_BATCH_SIZE):
                        await cursor.executemany(
                            statement, rows[start : start + PRIMARY_BATCH_SIZE]
                        )
    except BaseException:
        runtime.connection = None
        await connection.close()
        raise


def _apply_payload(
    payload: dict[str, dict[str, object]],
    schema: str,
    dsn: str | None = None,
) -> None:
    connection_string = dsn or os.environ.get(POSTGRES_DSN_ENV)
    if not connection_string:
        raise ValueError(f"{POSTGRES_DSN_ENV} is not configured.")
    runtime = getattr(_primary_thread_runtime, "runtime", None)
    if runtime is None or runtime.dsn != connection_string:
        if runtime is not None and runtime.connection is not None:
            runtime.runner.run(runtime.connection.close())
        runtime = _PrimaryThreadRuntime(
            asyncio.Runner(loop_factory=asyncio.SelectorEventLoop),
            connection_string,
        )
        _primary_thread_runtime.runtime = runtime
    runtime.runner.run(
        asyncio.wait_for(
            _apply_payload_async(payload, schema, runtime),
            timeout=PRIMARY_WRITE_TIMEOUT_SECONDS,
        )
    )


def _ensure_primary_worker(path: Path) -> None:
    resolved = path.resolve()
    with _primary_lock:
        worker = _primary_workers.get(resolved)
        if worker is not None and worker[0].is_alive():
            worker[1].set()
            return
        wake_event = threading.Event()
        thread = threading.Thread(
            target=_primary_outbox_worker,
            args=(resolved, wake_event),
            name="postgres-primary-outbox",
            daemon=True,
        )
        _primary_workers[resolved] = (thread, wake_event)
        thread.start()


def _ensure_primary_runtime(path: Path) -> None:
    _ensure_primary_outbox(path)
    resolved = path.resolve()
    with _primary_lock:
        recovered = resolved in _primary_recovered
    if not recovered:
        try:
            with closing(sqlite3.connect(path, timeout=5)) as connection:
                table_count = connection.execute(
                    """
                    SELECT COUNT(*) FROM sqlite_master
                    WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                      AND name != ?
                    """,
                    (PRIMARY_OUTBOX_TABLE,),
                ).fetchone()[0]
                depth = connection.execute(
                    f"""
                    SELECT COUNT(*) FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                    WHERE id > 0
                    """
                ).fetchone()[0]
            if table_count and not depth:
                _reconcile_sqlite_from_postgres(resolved)
            with closing(sqlite3.connect(path, timeout=5)) as connection:
                _create_primary_triggers(connection, resolved)
            with _primary_lock:
                _primary_recovered.add(resolved)
        except Exception as error:
            with _primary_lock:
                _primary_needs_reconciliation.add(resolved)
                _primary_recovered.add(resolved)
            _record_primary_failure(error, resolved)
    _ensure_primary_worker(resolved)


def _sqlite_upsert_statement(
    table: str, columns: Sequence[str], primary_key: Sequence[str]
) -> str:
    quoted_table = _quoted_sqlite_identifier(table)
    quoted_columns = ", ".join(_quoted_sqlite_identifier(column) for column in columns)
    placeholders = ", ".join("?" for _ in columns)
    conflict = ", ".join(_quoted_sqlite_identifier(column) for column in primary_key)
    updates = [column for column in columns if column not in primary_key]
    if updates:
        update_clause = ", ".join(
            f"{_quoted_sqlite_identifier(column)} = excluded."
            f"{_quoted_sqlite_identifier(column)}"
            for column in updates
        )
        conflict_clause = f"DO UPDATE SET {update_clause}"
    else:
        conflict_clause = "DO NOTHING"
    return (
        f"INSERT INTO {quoted_table} ({quoted_columns}) VALUES ({placeholders}) "
        f"ON CONFLICT ({conflict}) {conflict_clause}"
    )


def _reconcile_sqlite_from_postgres(path: Path) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        raise ValueError(f"{POSTGRES_DSN_ENV} is not configured.")
    schema = os.environ.get(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA)
    _validate_schema_name(schema)
    with closing(sqlite3.connect(path, timeout=5)) as metadata_connection:
        tables = _copy_order(_load_tables(metadata_connection))
    if not tables:
        return
    with psycopg.connect(
        dsn,
        connect_timeout=1,
        options=f"-c statement_timeout={PRIMARY_WRITE_TIMEOUT_MS}",
    ) as postgres_connection:
        with closing(sqlite3.connect(path, timeout=5)) as sqlite_connection:
            with sqlite_connection:
                for table in tables:
                    columns, primary_key = _table_metadata(sqlite_connection, table.name)
                    select = sql.SQL("SELECT {} FROM {}").format(
                        sql.SQL(", ").join(sql.Identifier(column) for column in columns),
                        sql.Identifier(schema, table.name),
                    )
                    cursor = postgres_connection.execute(select)
                    statement = _sqlite_upsert_statement(
                        table.name, columns, primary_key
                    )
                    while rows := cursor.fetchmany(PRIMARY_BATCH_SIZE):
                        sqlite_connection.executemany(statement, rows)


def _primary_outbox_worker(path: Path, wake_event: threading.Event) -> None:
    while True:
        try:
            if _drain_one_primary_transaction(path):
                continue
            with _primary_lock:
                needs_reconciliation = path in _primary_needs_reconciliation
            if needs_reconciliation:
                _reconcile_sqlite_from_postgres(path)
                with _primary_lock:
                    _primary_needs_reconciliation.discard(path)
                continue
            wake_event.wait(1.0)
            wake_event.clear()
        except Exception as error:
            _record_primary_failure(error, path)
            wake_event.wait(1.0)
            wake_event.clear()


def _drain_one_primary_transaction(path: Path) -> bool:
    full_resync_record: tuple[int, int] | None = None
    with closing(sqlite3.connect(path, timeout=1)) as connection:
        record = connection.execute(
            f"""
            SELECT id, transaction_id, table_name, primary_key_json,
                   full_resync, generation
            FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
            WHERE id > 0 ORDER BY id LIMIT 1
            """
        ).fetchone()
        if record is None:
            return False
        record_id, transaction_id, table, key_json, full_resync, generation = record
        if full_resync:
            full_resync_record = (record_id, generation)
        else:
            records = connection.execute(
                f"""
                SELECT table_name, primary_key_json
                FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                WHERE id > 0 AND transaction_id = ? ORDER BY id
                """,
                (transaction_id,),
            ).fetchall()
            payload = _payload_from_keys(connection, records)
            payload = dict(_ordered_payload(connection, payload))

    if full_resync_record is not None:
        return _drain_full_resync(path, *full_resync_record)
    schema = os.environ.get(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA)
    _apply_payload(payload, schema)
    with closing(sqlite3.connect(path, timeout=5)) as connection:
        with connection:
            connection.execute(
                f"""
                DELETE FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                WHERE id > 0 AND transaction_id = ? AND full_resync = 0
                """,
                (transaction_id,),
            )
    _clear_primary_degraded_if_drained(path)
    return True


def _drain_full_resync(path: Path, marker_id: int, generation: int) -> bool:
    schema = os.environ.get(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA)
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        raise ValueError(f"{POSTGRES_DSN_ENV} is not configured.")
    with closing(sqlite3.connect(path, timeout=5)) as sqlite_connection:
        tables = _copy_order(_load_tables(sqlite_connection))
        with psycopg.connect(
            dsn,
            connect_timeout=1,
            options=f"-c statement_timeout={PRIMARY_WRITE_TIMEOUT_MS}",
        ) as postgres_connection:
            for table in tables:
                columns, primary_key = _table_metadata(sqlite_connection, table.name)
                statement = _upsert_statement(
                    schema, table.name, columns, primary_key
                )
                selected = ", ".join(
                    _quoted_sqlite_identifier(column) for column in columns
                )
                offset = 0
                while True:
                    rows = sqlite_connection.execute(
                        f"""
                        SELECT {selected}
                        FROM {_quoted_sqlite_identifier(table.name)}
                        LIMIT ? OFFSET ?
                        """,
                        (PRIMARY_BATCH_SIZE, offset),
                    ).fetchall()
                    if not rows:
                        break
                    with postgres_connection.transaction():
                        with postgres_connection.cursor() as cursor:
                            cursor.executemany(statement, rows)
                    offset += len(rows)

    with closing(sqlite3.connect(path, timeout=5)) as connection:
        with connection:
            deleted = connection.execute(
                f"""
                DELETE FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                WHERE id = ? AND generation = ? AND full_resync = 1
                """,
                (marker_id, generation),
            ).rowcount
    if deleted:
        _clear_primary_degraded_if_drained(path)
    return bool(deleted)


def _repair_sqlite_rows_from_postgres(
    path: Path,
    payload: dict[str, dict[str, object]],
    schema: str,
) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        raise ValueError(f"{POSTGRES_DSN_ENV} is not configured.")
    with psycopg.connect(
        dsn,
        connect_timeout=1,
        options=f"-c statement_timeout={PRIMARY_WRITE_TIMEOUT_MS}",
    ) as postgres_connection:
        with closing(sqlite3.connect(path, timeout=5)) as sqlite_connection:
            with sqlite_connection:
                for table, data in payload.items():
                    columns = data["columns"]
                    primary_key = data["primary_key"]
                    keys = {
                        tuple(row[columns.index(column)] for column in primary_key)
                        for row in data["rows"]
                    }
                    if not keys:
                        continue
                    where = sql.SQL(" AND ").join(
                        sql.SQL("{} = %s").format(sql.Identifier(column))
                        for column in primary_key
                    )
                    statement = sql.SQL("SELECT {} FROM {} WHERE {}").format(
                        sql.SQL(", ").join(
                            sql.Identifier(column) for column in columns
                        ),
                        sql.Identifier(schema, table),
                        where,
                    )
                    sqlite_statement = _sqlite_upsert_statement(
                        table, columns, primary_key
                    )
                    for key in keys:
                        row = postgres_connection.execute(statement, key).fetchone()
                        if row is not None:
                            sqlite_connection.execute(sqlite_statement, row)


@contextmanager
def sqlite_write_connection(
    database_path: str | Path, *, timeout: float = 5.0
) -> Iterator[sqlite3.Connection]:
    """Apply the configured write ordering around one SQLite transaction."""
    backend = write_backend_mode()
    if backend == "postgres-primary":
        _ensure_primary_runtime(Path(database_path))
    else:
        _disable_primary_triggers(database_path)
    postgres_enabled = postgres_write_enabled()
    path = Path(database_path)
    connection = sqlite3.connect(path, timeout=timeout)
    changed_tables: set[str] = set()
    transaction_id = uuid.uuid4().hex
    try:
        if backend == "postgres-primary":
            connection.execute(
                f"""
                UPDATE {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                SET transaction_id = ? WHERE id = 0
                """,
                (transaction_id,),
            )
        elif postgres_enabled and not _excluded_sidecar(path):
            connection.set_authorizer(
                lambda action, table, column, database, source: _record_write(
                    changed_tables, action, table, column, database, source
                )
            )
    except BaseException:
        connection.close()
        raise
    try:
        yield connection
        if backend == "postgres-primary":
            _create_primary_triggers(connection, path)
            records = connection.execute(
                f"""
                SELECT table_name, primary_key_json
                FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                WHERE id > 0 AND transaction_id = ? ORDER BY id
                """,
                (transaction_id,),
            ).fetchall()
            payload = _payload_from_keys(connection, records)
            prior_depth = connection.execute(
                f"""
                SELECT COUNT(*) FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                WHERE id > 0 AND transaction_id != ?
                """,
                (transaction_id,),
            ).fetchone()[0]
            primary_failed = False
            schema = os.environ.get(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA)
            if payload and not prior_depth:
                ordered = _ordered_payload(connection, payload)
                try:
                    _apply_payload(dict(ordered), schema)
                    connection.execute(
                        f"""
                        DELETE FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                        WHERE id > 0 AND transaction_id = ?
                        """,
                        (transaction_id,),
                    )
                except Exception as error:
                    primary_failed = True
                    _record_primary_failure(error, path)
            if primary_failed or prior_depth:
                _enforce_primary_outbox_cap(connection, transaction_id)
            connection.execute(
                f"""
                UPDATE {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                SET transaction_id = '' WHERE id = 0
                """
            )
            try:
                _commit_primary_sqlite(connection)
            except sqlite3.Error:
                connection.rollback()
                if payload and not primary_failed:
                    _record_primary_sqlite_commit_failure()
                    try:
                        _repair_sqlite_rows_from_postgres(path, payload, schema)
                    except Exception as error:
                        _record_primary_repair_failure(error)
                raise
            if primary_failed or prior_depth:
                _wake_primary_worker(path)
            elif payload:
                with _primary_lock:
                    _primary_degraded_paths.discard(path.resolve())
        else:
            connection.commit()
            if changed_tables:
                _enqueue(path, changed_tables)
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def _enforce_primary_outbox_cap(
    connection: sqlite3.Connection, transaction_id: str
) -> None:
    marker = connection.execute(
        f"""
        SELECT id FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
        WHERE full_resync = 1 LIMIT 1
        """
    ).fetchone()
    if marker is not None:
        connection.execute(
            f"""
            DELETE FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
            WHERE id > 0 AND transaction_id = ? AND full_resync = 0
            """,
            (transaction_id,),
        )
        connection.execute(
            f"""
            UPDATE {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
            SET generation = generation + 1 WHERE id = ?
            """,
            (marker[0],),
        )
        return
    depth = connection.execute(
        f"""
        SELECT COUNT(*) FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
        WHERE id > 0
        """
    ).fetchone()[0]
    if depth > PRIMARY_OUTBOX_CAP:
        connection.execute(
            f"DELETE FROM {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)} WHERE id > 0"
        )
        connection.execute(
            f"""
            INSERT INTO {_quoted_sqlite_identifier(PRIMARY_OUTBOX_TABLE)}
                (transaction_id, table_name, primary_key_json, full_resync, generation)
            VALUES ('__full_resync__', '*', '[]', 1, 1)
            """
        )


def _commit_primary_sqlite(connection: sqlite3.Connection) -> None:
    connection.commit()


def _wake_primary_worker(path: Path) -> None:
    resolved = path.resolve()
    with _primary_lock:
        worker = _primary_workers.get(resolved)
        if worker is not None:
            worker[1].set()


def _clear_primary_degraded_if_drained(path: Path) -> None:
    try:
        if postgres_primary_outbox_depth(path):
            return
    except sqlite3.Error:
        return
    with _primary_lock:
        _primary_degraded_paths.discard(path.resolve())


def _record_primary_sqlite_commit_failure() -> None:
    global _primary_sqlite_commit_failures
    with _primary_lock:
        _primary_sqlite_commit_failures += 1
    _LOGGER.exception(
        "SQLite commit failed after PostgreSQL committed; attempting repair from PostgreSQL."
    )


def _record_primary_repair_failure(error: Exception) -> None:
    global _primary_sqlite_repair_failures
    with _primary_lock:
        _primary_sqlite_repair_failures += 1
    _LOGGER.error(
        "SQLite repair from PostgreSQL failed after a commit error (%s).",
        type(error).__name__,
    )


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
