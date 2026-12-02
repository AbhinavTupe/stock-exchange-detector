"""Idempotently repair a PostgreSQL write mirror from its SQLite source."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import sys

import psycopg

from telemetry.postgres_copy import (
    DEFAULT_SCHEMA,
    POSTGRES_DSN_ENV,
    _copy_order,
    _load_tables,
    _require_dsn,
    _validate_schema_name,
    open_sqlite_source,
    reset_postgres_sequences,
)
from telemetry.postgres_mirror import (
    _table_metadata,
    _upsert_statement,
    reset_telemetry_position,
)

DEFAULT_BATCH_SIZE = 1000
POSTGRES_SCHEMA_ENV = "TELEMETRY_POSTGRES_SCHEMA"


@dataclass(frozen=True)
class BackfillResult:
    table_rows: dict[str, int]


def backfill_database(
    source: str | Path,
    schema: str,
    dsn: str,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> BackfillResult:
    """Upsert the full current SQLite snapshot; reruns safely repair missed writes."""
    if batch_size < 1:
        raise ValueError("Batch size must be a positive integer.")
    _validate_schema_name(schema)
    dsn = _require_dsn(dsn)
    with open_sqlite_source(source) as sqlite_connection:
        tables = _load_tables(sqlite_connection)
        if not tables:
            raise ValueError("The SQLite source contains no application tables.")
        copy_order = _copy_order(tables)
        table_rows: dict[str, int] = {}
        with psycopg.connect(dsn) as postgres_connection:
            with postgres_connection.transaction():
                for table in copy_order:
                    columns, primary_key = _table_metadata(
                        sqlite_connection, table.name
                    )
                    statement = _upsert_statement(
                        schema, table.name, columns, primary_key
                    )
                    selected_columns = ", ".join(
                        '"' + column.replace('"', '""') + '"'
                        for column in columns
                    )
                    quoted_table = (
                        '"' + table.name.replace('"', '""') + '"'
                    )
                    source_cursor = sqlite_connection.execute(
                        f"SELECT {selected_columns} FROM {quoted_table}"
                    )
                    copied = 0
                    with postgres_connection.cursor() as cursor:
                        while rows := source_cursor.fetchmany(batch_size):
                            cursor.executemany(statement, rows)
                            copied += len(rows)
                    table_rows[table.name] = copied
                reset_postgres_sequences(
                    postgres_connection, schema, copy_order
                )
    reset_telemetry_position(source)
    return BackfillResult(table_rows=table_rows)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Idempotently backfill PostgreSQL from the SQLite source."
    )
    parser.add_argument("--source", required=True, help="SQLite database path")
    parser.add_argument(
        "--schema",
        default=os.environ.get(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA),
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument(
        "--dsn-env",
        default=POSTGRES_DSN_ENV,
        help=f"Environment variable holding the PostgreSQL DSN (default: {POSTGRES_DSN_ENV})",
    )
    return parser.parse_args()


def main() -> int:
    arguments = _arguments()
    dsn = os.environ.get(arguments.dsn_env)
    try:
        result = backfill_database(
            arguments.source,
            arguments.schema,
            dsn,
            batch_size=arguments.batch_size,
        )
    except (OSError, sqlite3.Error, psycopg.Error, ValueError) as error:
        message = str(error)
        if dsn:
            message = message.replace(dsn, "<connection string>")
        message = re.sub(
            r"(?i)(password\s*=\s*)(?:'[^']*'|\"[^\"]*\"|[^\s]+)",
            r"\1<redacted>",
            message,
        )
        message = re.sub(
            r"(?i)(postgres(?:ql)?://[^:/@\s]+:)[^@\s]+@",
            r"\1<redacted>@",
            message,
        )
        print(f"Backfill failed: {message}", file=sys.stderr)
        return 1

    print(f"Backfilled {len(result.table_rows)} tables into {arguments.schema!r}.")
    for table_name, count in sorted(result.table_rows.items()):
        print(f"  {table_name}: {count} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
