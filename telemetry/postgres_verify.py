"""Verify a Stage 1 PostgreSQL copy against its SQLite source."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Iterable, Sequence, TextIO

import psycopg
from psycopg import sql

from telemetry.postgres_copy import (
    DEFAULT_SCHEMA,
    POSTGRES_DSN_ENV,
    Table,
    _index_definitions,
    _load_tables,
    _quote_sqlite_identifier,
    _require_dsn,
    _rowid_primary_key_count,
    _source_index_count,
    _validate_schema_name,
    open_sqlite_source,
    postgres_type,
)

_CHECKSUM_MODULUS = 1 << 256
_TIMESTAMP_COLUMN = re.compile(
    r"(?:timestamp|_utc|_at(?:_|$)|(?:^|_)date(?:_|$)|_start(?:_|$)|_end(?:_|$))",
    re.IGNORECASE,
)


@dataclass
class _MultisetChecksum:
    count: int = 0
    total: int = 0
    xor: int = 0

    def add(self, value: bytes) -> None:
        digest = hashlib.sha256(value).digest()
        number = int.from_bytes(digest, "big")
        self.count += 1
        self.total = (self.total + number) % _CHECKSUM_MODULUS
        self.xor ^= number

    def hexdigest(self) -> str:
        payload = (
            self.count.to_bytes(16, "big")
            + self.total.to_bytes(32, "big")
            + self.xor.to_bytes(32, "big")
        )
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class TableVerification:
    row_count: int
    row_checksum: str
    column_checksums: dict[str, str]
    timestamp_ranges: dict[str, tuple[object | None, object | None]]


@dataclass
class VerificationReport:
    schema: str
    tables: dict[str, TableVerification] = field(default_factory=dict)
    source_index_count: int = 0
    explicit_index_count: int = 0
    expected_postgres_index_count: int = 0
    actual_postgres_index_count: int = 0
    differences: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.differences


def _encode_value(value: object) -> bytes:
    if value is None:
        return b"N"
    if isinstance(value, bool):
        return b"B1" if value else b"B0"
    if isinstance(value, int):
        return b"I" + str(value).encode("ascii")
    if isinstance(value, float):
        return b"F" + value.hex().encode("ascii")
    if isinstance(value, str):
        return b"S" + value.encode("utf-8")
    if isinstance(value, bytes):
        return b"X" + value
    if hasattr(value, "as_tuple"):
        return b"D" + str(value).encode("ascii")
    raise TypeError(f"Cannot checksum PostgreSQL/SQLite value type {type(value).__name__}.")


def _checksum_rows(
    rows: Iterable[Sequence[object]], column_names: tuple[str, ...]
) -> tuple[int, str, dict[str, str]]:
    row_checksum = _MultisetChecksum()
    column_checksums = {
        column_name: _MultisetChecksum() for column_name in column_names
    }
    count = 0
    for row in rows:
        encoded_values = [_encode_value(value) for value in row]
        for checksum, value in zip(column_checksums.values(), encoded_values):
            checksum.add(value)
        row_payload = b"".join(
            len(value).to_bytes(8, "big") + value for value in encoded_values
        )
        row_checksum.add(row_payload)
        count += 1
    return (
        count,
        row_checksum.hexdigest(),
        {name: checksum.hexdigest() for name, checksum in column_checksums.items()},
    )


def _timestamp_ranges(
    source_connection: sqlite3.Connection,
    postgres_connection: psycopg.Connection,
    schema: str,
    table: Table,
) -> tuple[
    dict[str, tuple[object | None, object | None]],
    dict[str, tuple[object | None, object | None]],
]:
    source_ranges: dict[str, tuple[object | None, object | None]] = {}
    postgres_ranges: dict[str, tuple[object | None, object | None]] = {}
    for column in table.columns:
        if not _TIMESTAMP_COLUMN.search(column.name):
            continue
        quoted = _quote_sqlite_identifier(column.name)
        source_cursor = source_connection.execute(
            f"SELECT MIN({quoted}), MAX({quoted}) "
            f"FROM {_quote_sqlite_identifier(table.name)}"
        )
        source_ranges[column.name] = source_cursor.fetchone()
        with postgres_connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("SELECT MIN({}), MAX({}) FROM {}.{}").format(
                    sql.Identifier(column.name),
                    sql.Identifier(column.name),
                    sql.Identifier(schema),
                    sql.Identifier(table.name),
                )
            )
            postgres_ranges[column.name] = cursor.fetchone()
    return source_ranges, postgres_ranges


def _target_table_names(
    connection: psycopg.Connection, schema: str
) -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s",
            (schema,),
        )
        return {row[0] for row in cursor.fetchall()}


def _target_column_metadata(
    connection: psycopg.Connection, schema: str, table: str
) -> tuple[tuple[str, str], ...]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s
            ORDER BY ordinal_position
            """,
            (schema, table),
        )
        return tuple(cursor.fetchall())


def _target_index_metadata(
    connection: psycopg.Connection, schema: str
) -> tuple[int, set[str]]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT indexname
            FROM pg_catalog.pg_indexes
            WHERE schemaname = %s
            ORDER BY indexname
            """,
            (schema,),
        )
        names = {row[0] for row in cursor.fetchall()}
    return len(names), names


def verify_copy(
    source: str | Path,
    schema: str,
    dsn: str,
) -> VerificationReport:
    dsn = _require_dsn(dsn)
    _validate_schema_name(schema)
    report = VerificationReport(schema=schema)

    with open_sqlite_source(source) as sqlite_connection:
        tables = _load_tables(sqlite_connection)
        if not tables:
            raise ValueError("The SQLite source contains no application tables.")
        expected_tables = {table.name for table in tables}
        source_indexes = _source_index_count(sqlite_connection, tables)
        explicit_indexes = _index_definitions(sqlite_connection)
        report.source_index_count = source_indexes
        report.explicit_index_count = len(explicit_indexes)
        report.expected_postgres_index_count = (
            source_indexes + _rowid_primary_key_count(tables)
        )

        with psycopg.connect(dsn) as postgres_connection:
            actual_tables = _target_table_names(postgres_connection, schema)
            if actual_tables != expected_tables:
                missing = sorted(expected_tables - actual_tables)
                extra = sorted(actual_tables - expected_tables)
                if missing:
                    report.differences.append(
                        "Missing PostgreSQL tables: " + ", ".join(missing)
                    )
                if extra:
                    report.differences.append(
                        "Unexpected PostgreSQL tables: " + ", ".join(extra)
                    )

            _, actual_index_names = _target_index_metadata(
                postgres_connection, schema
            )
            report.actual_postgres_index_count = len(actual_index_names)
            missing_indexes = sorted(
                {name for name, _ in explicit_indexes} - actual_index_names
            )
            if missing_indexes:
                report.differences.append(
                    "Missing explicit PostgreSQL indexes: "
                    + ", ".join(missing_indexes)
                )
            if (
                report.actual_postgres_index_count
                != report.expected_postgres_index_count
            ):
                report.differences.append(
                    "PostgreSQL index count differs: "
                    f"expected {report.expected_postgres_index_count}, "
                    f"found {report.actual_postgres_index_count}."
                )

            for table in tables:
                if table.name not in actual_tables:
                    continue
                source_column_names = tuple(column.name for column in table.columns)
                actual_columns = _target_column_metadata(
                    postgres_connection, schema, table.name
                )
                expected_columns = tuple(
                    (column.name, postgres_type(column.declared_type))
                    for column in table.columns
                )
                if actual_columns != expected_columns:
                    report.differences.append(
                        f"{table.name}: columns/types differ; "
                        f"expected {expected_columns!r}, found {actual_columns!r}."
                    )

                source_cursor = sqlite_connection.execute(
                    "SELECT "
                    + ", ".join(
                        _quote_sqlite_identifier(column.name)
                        for column in table.columns
                    )
                    + f" FROM {_quote_sqlite_identifier(table.name)}"
                )
                source_count, source_rows_checksum, source_column_checksums = (
                    _checksum_rows(source_cursor, source_column_names)
                )

                with postgres_connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL("SELECT {} FROM {}.{}").format(
                            sql.SQL(", ").join(
                                sql.Identifier(column.name) for column in table.columns
                            ),
                            sql.Identifier(schema),
                            sql.Identifier(table.name),
                        )
                    )
                    postgres_count, postgres_rows_checksum, postgres_column_checksums = (
                        _checksum_rows(cursor, source_column_names)
                    )

                if source_count != postgres_count:
                    report.differences.append(
                        f"{table.name}: row count differs; SQLite {source_count}, "
                        f"PostgreSQL {postgres_count}."
                    )
                if source_rows_checksum != postgres_rows_checksum:
                    report.differences.append(
                        f"{table.name}: row checksum differs."
                    )
                for column_name in source_column_names:
                    if (
                        source_column_checksums[column_name]
                        != postgres_column_checksums[column_name]
                    ):
                        report.differences.append(
                            f"{table.name}.{column_name}: column checksum differs."
                        )

                source_ranges, postgres_ranges = _timestamp_ranges(
                    sqlite_connection, postgres_connection, schema, table
                )
                for column_name, source_range in source_ranges.items():
                    if source_range != postgres_ranges[column_name]:
                        report.differences.append(
                            f"{table.name}.{column_name}: timestamp range differs."
                        )

                report.tables[table.name] = TableVerification(
                    row_count=source_count,
                    row_checksum=source_rows_checksum,
                    column_checksums=source_column_checksums,
                    timestamp_ranges=source_ranges,
                )
    return report


def print_report(report: VerificationReport, stream: TextIO = sys.stdout) -> None:
    print(
        f"Tables: {len(report.tables)} checked; "
        f"indexes: SQLite {report.source_index_count} total "
        f"({report.explicit_index_count} explicit), PostgreSQL "
        f"{report.actual_postgres_index_count} "
        f"(expected {report.expected_postgres_index_count}).",
        file=stream,
    )
    for table_name, result in sorted(report.tables.items()):
        ranges = "; ".join(
            f"{column}=[{minimum!r}, {maximum!r}]"
            for column, (minimum, maximum) in result.timestamp_ranges.items()
        )
        print(
            f"{table_name}: rows={result.row_count}, "
            f"row_checksum={result.row_checksum}"
            + (f", timestamps: {ranges}" if ranges else ""),
            file=stream,
        )
        print(
            "  column_checksums: "
            + ", ".join(
                f"{column}={checksum}"
                for column, checksum in result.column_checksums.items()
            ),
            file=stream,
        )
    if report.differences:
        print("Verification FAILED:", file=stream)
        for difference in report.differences:
            print(f"  {difference}", file=stream)
    else:
        print("Verification PASSED.", file=stream)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare a PostgreSQL Stage 1 copy with its SQLite source."
    )
    parser.add_argument("--source", required=True, help="SQLite database path")
    parser.add_argument("--schema", default=DEFAULT_SCHEMA)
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
        report = verify_copy(arguments.source, arguments.schema, dsn)
    except (OSError, sqlite3.Error, psycopg.Error, ValueError) as error:
        message = str(error)
        if dsn:
            message = message.replace(dsn, "<connection string>")
        print(f"Verification failed: {message}", file=sys.stderr)
        return 1
    print_report(report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
