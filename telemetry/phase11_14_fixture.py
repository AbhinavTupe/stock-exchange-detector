"""Build a clearly marked, disposable fixture for the Phase 11.14 UI demo."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from telemetry.bucket_analysis import (
    aggregate_15m_bucket,
    persist_bucket_summary,
    process_completed_bucket_windows,
    record_market_calendar_day,
)
from telemetry.experimental_shadow import (
    process_shadow_completed_buckets,
    shadow_database_path,
)
from telemetry.storage import initialize_database

INDIA = ZoneInfo("Asia/Kolkata")
METRICS = ("cpu", "ram", "tps")
FIXTURE_DAYS = (
    (date(2026, 10, 19), None),
    (date(2026, 10, 20), None),
    (date(2026, 10, 21), None),
    (date(2026, 10, 22), None),
    (date(2026, 10, 23), None),
    (date(2026, 10, 26), None),
    (date(2026, 10, 27), None),
    (date(2026, 10, 28), "cpu"),
    (date(2026, 10, 29), "ram"),
    (date(2026, 10, 30), "tps"),
)


def _insert_bucket(
    database_path: Path,
    trading_day: date,
    injected_metric: str | None,
) -> datetime:
    record_market_calendar_day(
        database_path,
        trading_day,
        is_trading_day=True,
        source="phase11.14-disposable-fixture",
    )
    bucket_start = datetime.combine(
        trading_day, time(9, 15), tzinfo=INDIA
    ).astimezone(timezone.utc)
    values = {
        "cpu": 95.0 if injected_metric == "cpu" else 40.0,
        "ram": 99.0 if injected_metric == "ram" else 50.0,
        "tps": 20000 if injected_metric == "tps" else 1000,
    }
    rows = [
        (
            (bucket_start + timedelta(seconds=index)).isoformat(),
            "NSE_SIM",
            values["cpu"],
            values["ram"],
            values["tps"],
            json.dumps(
                {
                    "session_phase": "opening",
                    "workload_profile": "weekday_market_session",
                    "data_origin": "historical_synthetic",
                    "anomaly_injected": injected_metric is not None,
                    "phase11_14_fixture_metric": injected_metric,
                }
            ),
        )
        for index in range(900)
    ]
    with sqlite3.connect(database_path) as connection:
        connection.executemany(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    summary = aggregate_15m_bucket(
        database_path,
        bucket_start,
        as_of_utc=bucket_start + timedelta(minutes=15),
    )
    persist_bucket_summary(database_path, summary)
    return bucket_start


def create_fixture(database_path: str | Path) -> Path:
    """Create a new fixture only; refuse any pre-existing database or sidecar."""
    path = Path(database_path).expanduser().resolve()
    sidecar_path = shadow_database_path(path)
    if path.exists() or sidecar_path.exists():
        raise FileExistsError(
            "Refusing to overwrite an existing database or shadow sidecar."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    initialize_database(path)
    created_at = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE historical_dataset_metadata (
                dataset_id INTEGER PRIMARY KEY CHECK (dataset_id = 1),
                dataset_type TEXT NOT NULL,
                created_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO historical_dataset_metadata
            VALUES (1, 'phase11_14_disposable_test_fixture', ?)
            """,
            (created_at,),
        )
        connection.execute(
            """
            CREATE TABLE phase11_14_disposable_fixture (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                warning TEXT NOT NULL,
                created_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO phase11_14_disposable_fixture
            VALUES (1, 'NOT LIVE TELEMETRY; disposable controlled test data', ?)
            """,
            (created_at,),
        )
    for trading_day, injected_metric in FIXTURE_DAYS:
        _insert_bucket(path, trading_day, injected_metric)
    latest_start = datetime.combine(
        FIXTURE_DAYS[-1][0], time(9, 15), tzinfo=INDIA
    ).astimezone(timezone.utc)
    process_completed_bucket_windows(
        path,
        now=latest_start + timedelta(minutes=15, seconds=1),
    )
    processed = process_shadow_completed_buckets(path)
    if processed != len(FIXTURE_DAYS) * len(METRICS):
        raise RuntimeError(
            f"Expected 30 stored shadow decisions; got {processed}."
        )
    with sqlite3.connect(path) as connection:
        integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Fixture database integrity check failed: {integrity}")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Create a new Phase 11.14 disposable dashboard fixture. "
            "Never point this command at a live database."
        )
    )
    parser.add_argument(
        "--database",
        type=Path,
        required=True,
        help="New fixture database path; existing database and sidecar are rejected.",
    )
    args = parser.parse_args()
    path = create_fixture(args.database)
    print(f"Disposable fixture created: {path}")
    print(f"Experimental sidecar: {shadow_database_path(path)}")
    print("Contains test-only CPU, RAM, and TPS injected target buckets.")
    print("This is not live telemetry and must never be used for detector approval.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
