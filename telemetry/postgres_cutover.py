"""Readiness checks and local profile switching for PostgreSQL cutover."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

import psycopg
from psycopg import sql
from dotenv import dotenv_values

from telemetry.postgres_backfill import backfill_database
from telemetry.postgres_copy import (
    DEFAULT_SCHEMA,
    POSTGRES_DSN_ENV,
    _load_tables,
    _quote_sqlite_identifier,
    _require_dsn,
    _validate_schema_name,
    open_sqlite_source,
)
from telemetry.postgres_verify import verify_copy
from telemetry.postgres_mirror import (
    WRITE_BACKEND_ENV,
    WRITE_MIRROR_ENV,
    _disable_primary_triggers,
    postgres_primary_outbox_depth,
)

POSTGRES_SCHEMA_ENV = "TELEMETRY_POSTGRES_SCHEMA"
PROFILE_PATH_ENV = "TELEMETRY_PROFILE_FILE"
DEFAULT_PROFILE = ".env.postgres"
DEFAULT_API_URL = "http://127.0.0.1:8007/api/health"


def _redact_error(error: Exception, dsn: str | None) -> str:
    message = str(error)
    if dsn:
        message = message.replace(dsn, "<connection string>")
    message = re.sub(
        r"(?i)(password\s*=\s*)(?:'[^']*'|\"[^\"]*\"|[^\s]+)",
        r"\1<redacted>",
        message,
    )
    return re.sub(
        r"(?i)(postgres(?:ql)?://[^:/@\s]+:)[^@\s]+@",
        r"\1<redacted>@",
        message,
    )


def _parse_timestamp(value: object | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _latest_timestamp_sqlite(connection: sqlite3.Connection) -> object | None:
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    if "telemetry_samples" not in tables:
        return None
    return connection.execute(
        "SELECT MAX(timestamp_utc) FROM telemetry_samples"
    ).fetchone()[0]


def _read_api_mirror_failures(api_url: str) -> tuple[bool, int | None]:
    try:
        with urlopen(api_url, timeout=1.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict):
            return True, None
        count = payload.get("postgres_mirror_failures")
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            return True, count
        return True, None
    except (
        OSError,
        URLError,
        TimeoutError,
        ValueError,
        json.JSONDecodeError,
        AttributeError,
    ):
        return False, None


def check_readiness(
    source: str | Path,
    schema: str,
    dsn: str | None,
    *,
    max_lag_seconds: float = 5.0,
    api_url: str = DEFAULT_API_URL,
) -> dict[str, Any]:
    """Compare SQLite and PostgreSQL without modifying either database."""
    report: dict[str, Any] = {
        "passed": False,
        "postgres": {"reachable": False, "schema_exists": False},
        "parity": {"status": "NOT_RUN", "differences": []},
        "tables": {},
        "api_reachable": False,
        "mirror_failures": None,
        "telemetry_samples": {
            "sqlite_latest": None,
            "postgres_latest": None,
            "lag_seconds": None,
        },
        "max_lag_seconds": max_lag_seconds,
    }
    try:
        if not math.isfinite(max_lag_seconds) or max_lag_seconds < 0:
            raise ValueError("--max-lag-seconds must be a finite non-negative number.")
        _validate_schema_name(schema)
        dsn = _require_dsn(dsn)
        with open_sqlite_source(source) as sqlite_connection:
            tables = _load_tables(sqlite_connection)
            sqlite_counts = {
                table.name: sqlite_connection.execute(
                    f"SELECT COUNT(*) FROM {_quote_sqlite_identifier(table.name)}"
                ).fetchone()[0]
                for table in tables
            }
            report["tables"] = {
                table_name: {"sqlite": count, "postgres": None}
                for table_name, count in sqlite_counts.items()
            }
            sqlite_latest = _latest_timestamp_sqlite(sqlite_connection)
            report["telemetry_samples"]["sqlite_latest"] = (
                str(sqlite_latest) if sqlite_latest is not None else None
            )

        with psycopg.connect(dsn) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            report["postgres"]["reachable"] = True
            report["postgres"]["schema_exists"] = connection.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s)",
                (schema,),
            ).fetchone()[0]
            if report["postgres"]["schema_exists"]:
                for table_name in sqlite_counts:
                    exists = connection.execute(
                        """
                        SELECT EXISTS(
                            SELECT 1
                            FROM information_schema.tables
                            WHERE table_schema = %s AND table_name = %s
                        )
                        """,
                        (schema, table_name),
                    ).fetchone()[0]
                    postgres_count = None
                    if exists:
                        postgres_count = connection.execute(
                            sql.SQL("SELECT COUNT(*) FROM {}.{}").format(
                                sql.Identifier(schema), sql.Identifier(table_name)
                            )
                        ).fetchone()[0]
                    report["tables"][table_name]["postgres"] = postgres_count

                postgres_table_exists = connection.execute(
                    """
                    SELECT EXISTS(
                        SELECT 1
                        FROM information_schema.tables
                        WHERE table_schema = %s AND table_name = 'telemetry_samples'
                    )
                    """,
                    (schema,),
                ).fetchone()[0]
                postgres_latest = None
                if postgres_table_exists:
                    postgres_latest = connection.execute(
                        sql.SQL("SELECT MAX(timestamp_utc) FROM {}.telemetry_samples")
                        .format(sql.Identifier(schema))
                    ).fetchone()[0]
                report["telemetry_samples"]["postgres_latest"] = (
                    str(postgres_latest) if postgres_latest is not None else None
                )
                sqlite_datetime = _parse_timestamp(sqlite_latest)
                postgres_datetime = _parse_timestamp(postgres_latest)
                if sqlite_datetime is not None and postgres_datetime is not None:
                    report["telemetry_samples"]["lag_seconds"] = max(
                        0.0,
                        (sqlite_datetime - postgres_datetime).total_seconds(),
                    )
                parity = verify_copy(source, schema, dsn)
                report["parity"] = {
                    "status": "PASSED" if parity.ok else "FAILED",
                    "differences": parity.differences,
                }
    except (OSError, sqlite3.Error, psycopg.Error, ValueError, TypeError) as error:
        report["error"] = _redact_error(error, dsn)

    api_reachable, mirror_failures = _read_api_mirror_failures(api_url)
    report["api_reachable"] = api_reachable
    report["mirror_failures"] = mirror_failures
    lag_seconds = report["telemetry_samples"]["lag_seconds"]
    report["passed"] = bool(
        report["postgres"]["reachable"]
        and report["postgres"]["schema_exists"]
        and report["parity"]["status"] == "PASSED"
        and lag_seconds is not None
        and lag_seconds <= max_lag_seconds
    )
    return report


def write_profile(
    profile: str | Path,
    *,
    read_backend: str,
    write_mirror: str = "off",
    write_backend: str = "sqlite",
    schema: str,
) -> None:
    if read_backend not in {"sqlite", "postgres"}:
        raise ValueError("read backend must be 'sqlite' or 'postgres'.")
    if write_mirror not in {"off", "postgres"}:
        raise ValueError("write mirror must be 'off' or 'postgres'.")
    if write_backend not in {"sqlite", "postgres", "postgres-primary"}:
        raise ValueError(
            "write backend must be 'sqlite', 'postgres', or 'postgres-primary'."
        )
    _validate_schema_name(schema)
    contents = (
        f"# PostgreSQL DSN is supplied via the {POSTGRES_DSN_ENV} environment variable.\n"
        f"TELEMETRY_READ_BACKEND={read_backend}\n"
        f"{WRITE_MIRROR_ENV}={write_mirror}\n"
        f"{WRITE_BACKEND_ENV}={write_backend}\n"
        f"{POSTGRES_SCHEMA_ENV}={schema}\n"
    )
    Path(profile).write_text(contents, encoding="utf-8")


def enable_cutover(
    source: str | Path,
    schema: str,
    dsn: str | None,
    profile: str | Path,
    *,
    max_lag_seconds: float = 5.0,
    api_url: str = DEFAULT_API_URL,
) -> dict[str, Any]:
    """Backfill, verify readiness, then write the PostgreSQL profile."""
    backfill_database(source, schema, _require_dsn(dsn))
    report = check_readiness(
        source,
        schema,
        dsn,
        max_lag_seconds=max_lag_seconds,
        api_url=api_url,
    )
    if report["passed"]:
        write_profile(
            profile,
            read_backend="postgres",
            write_mirror="off",
            write_backend="postgres-primary",
            schema=schema,
        )
    return report


def _profile_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--profile",
        default=os.environ.get(PROFILE_PATH_ENV, DEFAULT_PROFILE),
        help=f"Local environment profile (default: {DEFAULT_PROFILE})",
    )


def _source_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", required=True, help="SQLite database path")
    parser.add_argument(
        "--schema",
        default=os.environ.get(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA),
    )
    parser.add_argument(
        "--max-lag-seconds",
        type=float,
        default=5.0,
        help="Maximum allowed SQLite-to-PostgreSQL telemetry lag (default: 5)",
    )
    parser.add_argument("--api-url", default=DEFAULT_API_URL)
    _profile_arguments(parser)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check PostgreSQL cutover readiness or switch/rollback the local profile."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="Read-only readiness check")
    _source_arguments(check_parser)
    enable_parser = commands.add_parser(
        "enable", help="Backfill, verify readiness, and enable PostgreSQL"
    )
    _source_arguments(enable_parser)
    rollback_parser = commands.add_parser(
        "rollback", help="Switch the local profile back to SQLite"
    )
    _profile_arguments(rollback_parser)
    rollback_parser.add_argument(
        "--schema", default=os.environ.get(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA)
    )
    rollback_parser.add_argument(
        "--source",
        default=os.environ.get("DATABASE_PATH", "data/telemetry.db"),
        help="SQLite database path used to report pending primary outbox entries",
    )
    status_parser = commands.add_parser("status", help="Show the local profile mode")
    _profile_arguments(status_parser)
    return parser.parse_args()


def _print_report(report: dict[str, Any]) -> None:
    print(json.dumps(report, indent=2, sort_keys=True))


def main() -> int:
    arguments = _arguments()
    if arguments.command == "status":
        values = dotenv_values(".env")
        values.update(dotenv_values(arguments.profile))
        read_backend = os.environ.get(
            "TELEMETRY_READ_BACKEND",
            values.get("TELEMETRY_READ_BACKEND") or "sqlite",
        )
        write_mirror = os.environ.get(
            WRITE_MIRROR_ENV,
            values.get("TELEMETRY_WRITE_MIRROR") or "off",
        )
        write_backend = os.environ.get(
            WRITE_BACKEND_ENV,
            values.get(WRITE_BACKEND_ENV) or "sqlite",
        )
        print(
            f"read={read_backend}; write={write_backend}; mirror={write_mirror}"
        )
        return 0

    if arguments.command == "rollback":
        try:
            outbox_depth = postgres_primary_outbox_depth(arguments.source)
            outbox_state = "empty" if outbox_depth == 0 else "pending"
            _disable_primary_triggers(arguments.source)
        except (OSError, sqlite3.Error):
            outbox_depth = None
            outbox_state = "unavailable"
        try:
            write_profile(
                arguments.profile,
                read_backend="sqlite",
                write_mirror="off",
                write_backend="sqlite",
                schema=arguments.schema,
            )
        except (OSError, ValueError) as error:
            print(f"Rollback failed: {error}", file=sys.stderr)
            return 1
        print(
            "Profile switched to read=sqlite; write=sqlite; mirror=off: "
            f"{arguments.profile}"
        )
        print(
            f"Primary outbox state at {arguments.source}: {outbox_state}"
            + (f" ({outbox_depth} entries)" if outbox_depth is not None else "")
        )
        return 0

    dsn = os.environ.get(POSTGRES_DSN_ENV)
    try:
        if arguments.command == "check":
            report = check_readiness(
                arguments.source,
                arguments.schema,
                dsn,
                max_lag_seconds=arguments.max_lag_seconds,
                api_url=arguments.api_url,
            )
        else:
            report = enable_cutover(
                arguments.source,
                arguments.schema,
                dsn,
                arguments.profile,
                max_lag_seconds=arguments.max_lag_seconds,
                api_url=arguments.api_url,
            )
    except (OSError, sqlite3.Error, psycopg.Error, ValueError) as error:
        report = {"passed": False, "error": _redact_error(error, dsn)}
    _print_report(report)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
