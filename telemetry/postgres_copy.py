"""One-way, schema-preserving SQLite-to-PostgreSQL Stage 1 copy utility."""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from typing import Iterator, Sequence

import psycopg
from psycopg import sql

POSTGRES_DSN_ENV = "TELEMETRY_POSTGRES_DSN"
DEFAULT_SCHEMA = "stage1_sqlite_copy"
DEFAULT_BATCH_SIZE = 1000


@dataclass(frozen=True)
class Column:
    name: str
    declared_type: str
    primary_key_order: int
    hidden: int


@dataclass(frozen=True)
class Table:
    name: str
    create_sql: str
    columns: tuple[Column, ...]
    referenced_tables: tuple[str, ...]

    @property
    def insert_columns(self) -> tuple[Column, ...]:
        return tuple(column for column in self.columns if column.hidden == 0)


@dataclass(frozen=True)
class CopyResult:
    table_rows: dict[str, int]
    source_index_count: int
    explicit_index_count: int
    expected_postgres_index_count: int


class TargetSchemaNotEmptyError(ValueError):
    """Raised when a destination schema already contains PostgreSQL objects."""


def postgres_type(declared_type: str) -> str:
    """Map SQLite affinities to stable PostgreSQL types without parsing values."""
    normalized = declared_type.strip().upper()
    if "INT" in normalized or "BOOL" in normalized:
        return "bigint"
    if any(token in normalized for token in ("CHAR", "CLOB", "TEXT", "DATE", "TIME")):
        return "text"
    if "BLOB" in normalized:
        return "bytea"
    if any(token in normalized for token in ("REAL", "FLOA", "DOUB")):
        return "double precision"
    if any(token in normalized for token in ("NUMERIC", "DECIMAL")):
        return "numeric"
    return "text"


def _quote_sqlite_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _source_uri(path: Path) -> str:
    return f"{path.as_uri()}?mode=ro"


@contextmanager
def open_sqlite_source(path: str | Path) -> Iterator[sqlite3.Connection]:
    """Open the source read-only, recovering a journal only on a temporary copy."""
    source = Path(path).resolve(strict=True)
    if not source.is_file():
        raise ValueError(f"SQLite source is not a file: {source}")

    sidecars = {
        suffix: Path(f"{source}{suffix}")
        for suffix in ("-journal", "-wal", "-shm")
    }
    if not any(sidecar.exists() for sidecar in sidecars.values()):
        connection = sqlite3.connect(_source_uri(source), uri=True)
        try:
            connection.execute("PRAGMA query_only = ON")
            yield connection
        finally:
            connection.close()
        return

    with TemporaryDirectory(prefix="postgres-stage1-sqlite-") as directory:
        snapshot = Path(directory) / source.name
        shutil.copy2(source, snapshot)
        for suffix, sidecar in sidecars.items():
            if sidecar.exists():
                shutil.copy2(sidecar, Path(f"{snapshot}{suffix}"))

        with closing(sqlite3.connect(snapshot)) as recovery_connection:
            result = recovery_connection.execute("PRAGMA integrity_check").fetchone()
            if result is None or result[0] != "ok":
                raise sqlite3.DatabaseError(
                    f"SQLite snapshot integrity check failed: {result!r}"
                )

        connection = sqlite3.connect(_source_uri(snapshot.resolve()), uri=True)
        try:
            connection.execute("PRAGMA query_only = ON")
            yield connection
        finally:
            connection.close()


def _load_tables(connection: sqlite3.Connection) -> tuple[Table, ...]:
    tables: list[Table] = []
    table_rows = connection.execute(
        """
        SELECT name, sql
        FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
          AND name != '_telemetry_postgres_primary_outbox'
        ORDER BY name
        """
    ).fetchall()
    for name, create_sql in table_rows:
        if not create_sql:
            raise ValueError(f"Cannot copy SQLite virtual table {name!r}.")
        if re.search(r"\bCREATE\s+VIRTUAL\s+TABLE\b", create_sql, re.IGNORECASE):
            raise ValueError(f"Cannot copy SQLite virtual table {name!r}.")

        columns = tuple(
            Column(
                name=row[1],
                declared_type=row[2] or "",
                primary_key_order=row[5],
                hidden=row[6],
            )
            for row in connection.execute(
                f"PRAGMA table_xinfo({_quote_sqlite_identifier(name)})"
            )
        )
        if any(column.hidden == 1 for column in columns):
            raise ValueError(f"Cannot copy hidden virtual-table columns in {name!r}.")

        references = tuple(
            sorted(
                {
                    row[2]
                    for row in connection.execute(
                        f"PRAGMA foreign_key_list({_quote_sqlite_identifier(name)})"
                    )
                }
            )
        )
        tables.append(Table(name, create_sql, columns, references))
    return tuple(tables)


def _copy_order(tables: Sequence[Table]) -> tuple[Table, ...]:
    """Order rows parent-first so PostgreSQL foreign keys remain enabled."""
    by_name = {table.name: table for table in tables}
    dependencies = {
        table.name: set(table.referenced_tables).intersection(by_name)
        for table in tables
    }
    ordered: list[Table] = []
    ready = sorted(name for name, deps in dependencies.items() if not deps)
    while ready:
        name = ready.pop(0)
        ordered.append(by_name[name])
        for child, deps in dependencies.items():
            if name in deps:
                deps.remove(name)
                if not deps and by_name[child] not in ordered and child not in ready:
                    ready.append(child)
                    ready.sort()
    if len(ordered) != len(tables):
        remaining = sorted(set(by_name).difference(table.name for table in ordered))
        raise ValueError(
            "Cannot copy cyclic SQLite foreign-key dependencies: "
            + ", ".join(remaining)
        )
    return tuple(ordered)


def _postgres_create_table(table: Table) -> str:
    definition = table.create_sql.strip().rstrip(";")
    if re.search(r"\bWITHOUT\s+ROWID\b", definition, re.IGNORECASE):
        definition = re.sub(
            r"\s+WITHOUT\s+ROWID\s*$", "", definition, flags=re.IGNORECASE
        )
    definition = re.sub(r"\s+STRICT\s*$", "", definition, flags=re.IGNORECASE)
    open_paren = definition.find("(")
    if open_paren < 0:
        raise ValueError(f"Unrecognized SQLite table definition for {table.name!r}.")

    body = definition[open_paren:]
    body = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
        body,
        flags=re.IGNORECASE,
    )
    body = re.sub(
        r"\b(?:TINYINT|SMALLINT|MEDIUMINT|BIGINT|INT|INTEGER|BOOLEAN)\b",
        "BIGINT",
        body,
        flags=re.IGNORECASE,
    )
    body = re.sub(
        r"\b(?:REAL|FLOAT(?:\s*\(\s*\d+\s*\))?|DOUBLE(?:\s+PRECISION)?)\b",
        "DOUBLE PRECISION",
        body,
        flags=re.IGNORECASE,
    )
    body = re.sub(
        r"\b(?:DATETIME|TIMESTAMP|DATE)\b", "TEXT", body, flags=re.IGNORECASE
    )
    body = re.sub(r"\bBLOB\b", "BYTEA", body, flags=re.IGNORECASE)
    body = re.sub(
        r"\b(?:CHARACTER\s+VARYING|VARCHAR|CHARACTER|CHAR|CLOB)"
        r"(?:\s*\(\s*\d+\s*\))?",
        "TEXT",
        body,
        flags=re.IGNORECASE,
    )
    if re.search(r"\bAUTOINCREMENT\b", body, re.IGNORECASE):
        raise ValueError(
            f"Unsupported SQLite AUTOINCREMENT definition in {table.name!r}."
        )
    quoted_name = '"' + table.name.replace('"', '""') + '"'
    return f"CREATE TABLE {quoted_name} {body}"


def _index_definitions(connection: sqlite3.Connection) -> tuple[tuple[str, str], ...]:
    return tuple(
        (name, statement)
        for name, statement in connection.execute(
            """
            SELECT name, sql
            FROM sqlite_master
            WHERE type = 'index' AND sql IS NOT NULL
              AND tbl_name != '_telemetry_postgres_primary_outbox'
            ORDER BY name
            """
        )
    )


def _source_index_count(
    connection: sqlite3.Connection, tables: Sequence[Table]
) -> int:
    return sum(
        len(
            connection.execute(
                f"PRAGMA index_list({_quote_sqlite_identifier(table.name)})"
            ).fetchall()
        )
        for table in tables
    )


def _rowid_primary_key_count(tables: Sequence[Table]) -> int:
    count = 0
    for table in tables:
        primary_key = [
            column for column in table.columns if column.primary_key_order > 0
        ]
        if (
            not re.search(r"\bWITHOUT\s+ROWID\b", table.create_sql, re.IGNORECASE)
            and len(primary_key) == 1
            and primary_key[0].declared_type.strip().upper() == "INTEGER"
        ):
            count += 1
    return count


def _require_dsn(dsn: str | None) -> str:
    if not dsn or not dsn.strip():
        raise ValueError(
            f"Set the PostgreSQL connection string in {POSTGRES_DSN_ENV}."
        )
    return dsn


def _validate_schema_name(schema: str) -> None:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema) is None:
        raise ValueError(
            "PostgreSQL schema names must be simple identifiers "
            "containing only ASCII letters, digits, and underscores."
        )
    if len(schema.encode("utf-8")) > 63:
        raise ValueError("PostgreSQL schema names cannot exceed 63 UTF-8 bytes.")
    normalized = schema.lower()
    if (
        normalized == "public"
        or normalized.startswith("pg_")
        or normalized == "information_schema"
    ):
        raise ValueError(f"Refusing to use protected PostgreSQL schema {schema!r}.")


def _schema_has_objects(cursor: psycopg.Cursor, oid: int) -> bool:
    cursor.execute(
        """
        SELECT
            EXISTS (SELECT 1 FROM pg_class WHERE relnamespace = %s)
            OR EXISTS (SELECT 1 FROM pg_proc WHERE pronamespace = %s)
            OR EXISTS (
                SELECT 1 FROM pg_type
                WHERE typnamespace = %s AND typrelid = 0 AND typelem = 0
            )
        """,
        (oid, oid, oid),
    )
    return bool(cursor.fetchone()[0])


def _copy_table_rows(
    sqlite_connection: sqlite3.Connection,
    postgres_connection: psycopg.Connection,
    table: Table,
    batch_size: int,
) -> int:
    columns = table.insert_columns
    if not columns:
        raise ValueError(f"SQLite table {table.name!r} has no writable columns.")

    identifiers = sql.SQL(", ").join(sql.Identifier(column.name) for column in columns)
    statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table.name),
        identifiers,
        sql.SQL(", ").join(sql.Placeholder() for _ in columns),
    )
    select_columns = ", ".join(
        _quote_sqlite_identifier(column.name) for column in columns
    )
    select_statement = (
        f"SELECT {select_columns} FROM {_quote_sqlite_identifier(table.name)}"
    )

    copied = 0
    source_cursor = sqlite_connection.execute(select_statement)
    with postgres_connection.cursor() as destination_cursor:
        while rows := source_cursor.fetchmany(batch_size):
            destination_cursor.executemany(statement, rows)
            copied += len(rows)
    return copied


def reset_postgres_sequences(
    postgres_connection: psycopg.Connection,
    schema: str,
    tables: Sequence[Table],
) -> None:
    """Set identity sequences after copying rows with their SQLite keys."""
    with postgres_connection.cursor() as cursor:
        for table in tables:
            for column in table.columns:
                if column.primary_key_order == 0:
                    continue
                qualified_table = sql.Identifier(schema, table.name).as_string(
                    postgres_connection
                )
                cursor.execute(
                    "SELECT pg_get_serial_sequence(%s, %s)",
                    (qualified_table, column.name),
                )
                sequence = cursor.fetchone()[0]
                if sequence is None:
                    continue
                cursor.execute(
                    sql.SQL("SELECT MAX({}) FROM {}").format(
                        sql.Identifier(column.name),
                        sql.Identifier(schema, table.name),
                    )
                )
                maximum = cursor.fetchone()[0]
                next_value = int(maximum) + 1 if maximum is not None else 1
                cursor.execute(
                    "SELECT setval(%s::regclass, %s, false)",
                    (sequence, next_value),
                )


def copy_database(
    source: str | Path,
    schema: str,
    dsn: str,
    *,
    replace: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> CopyResult:
    if batch_size < 1:
        raise ValueError("Batch size must be a positive integer.")
    _validate_schema_name(schema)
    dsn = _require_dsn(dsn)

    with open_sqlite_source(source) as sqlite_connection:
        tables = _load_tables(sqlite_connection)
        if not tables:
            raise ValueError("The SQLite source contains no application tables.")
        copy_order = _copy_order(tables)
        explicit_indexes = _index_definitions(sqlite_connection)
        source_indexes = _source_index_count(sqlite_connection, tables)
        expected_indexes = source_indexes + _rowid_primary_key_count(tables)

        with psycopg.connect(dsn) as postgres_connection:
            with postgres_connection.transaction():
                with postgres_connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT oid FROM pg_namespace WHERE nspname = %s", (schema,)
                    )
                    namespace = cursor.fetchone()
                    if namespace is not None:
                        if replace:
                            cursor.execute(
                                sql.SQL("DROP SCHEMA {} CASCADE").format(
                                    sql.Identifier(schema)
                                )
                            )
                            namespace = None
                        elif _schema_has_objects(cursor, namespace[0]):
                            raise TargetSchemaNotEmptyError(
                                f"Target schema {schema!r} is not empty; "
                                "use --replace to replace that schema."
                            )

                    if namespace is None:
                        cursor.execute(
                            sql.SQL("CREATE SCHEMA {}").format(
                                sql.Identifier(schema)
                            )
                        )
                    cursor.execute(
                        sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(
                            sql.Identifier(schema)
                        )
                    )

                    for table in copy_order:
                        cursor.execute(_postgres_create_table(table))

                table_rows = {
                    table.name: _copy_table_rows(
                        sqlite_connection,
                        postgres_connection,
                        table,
                        batch_size,
                    )
                    for table in copy_order
                }
                reset_postgres_sequences(
                    postgres_connection, schema, copy_order
                )
                with postgres_connection.cursor() as cursor:
                    for _, statement in explicit_indexes:
                        cursor.execute(statement)

    return CopyResult(
        table_rows=table_rows,
        source_index_count=source_indexes,
        explicit_index_count=len(explicit_indexes),
        expected_postgres_index_count=expected_indexes,
    )


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Copy all SQLite application tables into an isolated PostgreSQL schema."
    )
    parser.add_argument("--source", required=True, help="SQLite database path")
    parser.add_argument("--schema", default=DEFAULT_SCHEMA)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Drop and recreate the selected target schema (destructive).",
    )
    parser.add_argument(
        "--dsn-env",
        default=POSTGRES_DSN_ENV,
        help=f"Environment variable holding the PostgreSQL DSN (default: {POSTGRES_DSN_ENV})",
    )
    return parser.parse_args()


def main() -> int:
    arguments = _arguments()
    try:
        result = copy_database(
            arguments.source,
            arguments.schema,
            os.environ.get(arguments.dsn_env),
            replace=arguments.replace,
            batch_size=arguments.batch_size,
        )
    except (OSError, sqlite3.Error, psycopg.Error, ValueError) as error:
        message = str(error)
        dsn = os.environ.get(arguments.dsn_env)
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
        print(f"Copy failed: {message}", file=sys.stderr)
        return 1

    print(f"Copied {len(result.table_rows)} tables into {arguments.schema!r}.")
    for table_name, count in sorted(result.table_rows.items()):
        print(f"  {table_name}: {count} rows")
    print(
        "Indexes: "
        f"{result.source_index_count} SQLite total "
        f"({result.explicit_index_count} explicit); "
        f"{result.expected_postgres_index_count} expected PostgreSQL indexes."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
