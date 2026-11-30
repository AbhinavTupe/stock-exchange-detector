"""Create a separate, generator-backed history database for the final demo."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import random
import sqlite3
from zoneinfo import ZoneInfo

from telemetry.bucket_analysis import (
    aggregate_15m_bucket,
    persist_bucket_summary,
    record_market_calendar_day,
    trading_bucket_starts,
)
from telemetry.config import parse_market_sessions
from telemetry.generator import generate_sample
from telemetry.market_calendar_2026 import (
    market_calendar_2026_dates,
    load_2026_market_calendar,
)
from telemetry.storage import initialize_database

INDIA = ZoneInfo("Asia/Kolkata")
HISTORY_DAYS = 7
SEED = 111015
INSERT_BATCH_SIZE = 3000
HISTORY_SESSIONS = parse_market_sessions("09:15-15:30")


def _recent_trading_days(count: int) -> list[date]:
    today = datetime.now(INDIA).date()
    calendar = market_calendar_2026_dates()
    selected: list[date] = []
    current = today - timedelta(days=1)
    while len(selected) < count:
        if calendar.get(current, False):
            selected.append(current)
        current -= timedelta(days=1)
    return list(reversed(selected))


def create_historical_database(database_path: str | Path) -> Path:
    """Create, never overwrite, a normal-only dataset using the project generator."""
    path = Path(database_path).expanduser().resolve()
    if path.exists():
        raise FileExistsError(
            f"Refusing to overwrite an existing Phase 11.15 history DB: {path}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    initialize_database(path)
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE historical_dataset_metadata (
                dataset_id INTEGER PRIMARY KEY CHECK (dataset_id = 1),
                dataset_type TEXT NOT NULL,
                generator TEXT NOT NULL,
                seed INTEGER NOT NULL,
                history_days INTEGER NOT NULL,
                created_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO historical_dataset_metadata
            VALUES (1, 'phase11_15_demo_normal_history',
                    'telemetry.generator.generate_sample', ?, ?, ?)
            """,
            (SEED, HISTORY_DAYS, now),
        )
    load_2026_market_calendar(path)
    rng = random.Random(SEED)
    generated_days = _recent_trading_days(HISTORY_DAYS)
    sample_count = 0
    for trading_day in generated_days:
        record_market_calendar_day(
            path,
            trading_day,
            is_trading_day=True,
            source="2026 NSE/BSE calendar; Phase 11.15 generated history",
        )
        current = datetime.combine(
            trading_day, time(9, 15), tzinfo=INDIA
        ).astimezone(timezone.utc)
        end = datetime.combine(
            trading_day, time(15, 30), tzinfo=INDIA
        ).astimezone(timezone.utc)
        batch: list[tuple[str, str, float, float, int, str]] = []
        while current < end:
            sample = generate_sample(current, HISTORY_SESSIONS, rng=rng)
            context = {
                **sample.workload_context,
                "data_origin": "historical_synthetic",
                "phase11_15_generator_seed": SEED,
            }
            batch.append(
                (
                    sample.timestamp.isoformat(),
                    sample.source_label,
                    sample.cpu_utilization_pct,
                    sample.ram_utilization_pct,
                    sample.transaction_throughput_tps,
                    json.dumps(context, sort_keys=True),
                )
            )
            if len(batch) >= INSERT_BATCH_SIZE:
                _insert_samples(path, batch)
                sample_count += len(batch)
                batch.clear()
            current += timedelta(seconds=1)
        if batch:
            _insert_samples(path, batch)
            sample_count += len(batch)

        for bucket_start in trading_bucket_starts(trading_day):
            summary = aggregate_15m_bucket(
                path,
                bucket_start,
                as_of_utc=bucket_start + timedelta(minutes=15),
            )
            persist_bucket_summary(path, summary)
    with sqlite3.connect(path) as connection:
        integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
        bucket_count = connection.execute(
            """
            SELECT COUNT(*) FROM telemetry_buckets_15m
            WHERE data_origin = 'historical_synthetic'
              AND is_complete = 1 AND is_contaminated = 0
            """
        ).fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"History DB integrity check failed: {integrity}")
        if bucket_count != HISTORY_DAYS * 25:
            raise RuntimeError(
                f"Expected {HISTORY_DAYS * 25} complete clean buckets, "
                f"found {bucket_count}."
            )
    print(f"Historical demo database: {path}")
    print(f"Generator seed: {SEED}; trading days: {generated_days}")
    print(f"Samples: {sample_count}; clean complete 15-minute buckets: {bucket_count}")
    print("Origin: historical_synthetic; anomaly injection: none.")
    return path


def _insert_samples(
    database_path: Path,
    rows: list[tuple[str, str, float, float, int, str]],
) -> None:
    with sqlite3.connect(database_path, timeout=30) as connection:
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Create a new, separately labelled Phase 11.15 synthetic history "
            "database. Existing files are never overwritten."
        )
    )
    parser.add_argument("--database", type=Path, required=True)
    path = create_historical_database(parser.parse_args().database)
    print(f"Database size: {path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
