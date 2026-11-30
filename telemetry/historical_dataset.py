"""Generate and validate an isolated seven-day synthetic telemetry database."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import random
import sqlite3
import statistics
from typing import Any

from telemetry.anomaly_15m import process_completed_windows
from telemetry.config import SessionWindow, load_config
from telemetry.generator import INDIA_TIMEZONE, generate_sample
from telemetry.storage import initialize_database

DEFAULT_START = datetime(2026, 10, 26, 0, 0, tzinfo=INDIA_TIMEZONE)
DEFAULT_DAYS = 7
DEFAULT_SEED = 7112026
DEFAULT_OUTPUT = Path("data/historical_synthetic_7d.db")
INSERT_BATCH_SIZE = 5000

_RAM_REFERENCE = {
    "opening": (60.0, 3500.0, 62.0),
    "midday": (50.0, 2800.0, 60.0),
    "closing": (68.0, 5000.0, 63.0),
    "weekday_off_session": (23.0, 210.0, 46.0),
    "weekend": (12.5, 20.0, 40.0),
    "weekday_market_session": (55.0, 3200.0, 60.0),
}


def _parse_aware_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "start must be an ISO-8601 timestamp with a timezone offset"
        ) from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError(
            "start must be an ISO-8601 timestamp with a timezone offset"
        )
    if parsed.microsecond:
        raise argparse.ArgumentTypeError(
            "start must be aligned to a whole second"
        )
    return parsed


def _ram_with_load_correlation(
    phase: str,
    cpu_pct: float,
    throughput_tps: int,
    base_ram_pct: float,
    rng: random.Random,
) -> float:
    cpu_center, throughput_center, _ = _RAM_REFERENCE.get(
        phase, _RAM_REFERENCE["weekday_market_session"]
    )
    modeled_ram = (
        base_ram_pct
        + 0.12 * (cpu_pct - cpu_center)
        + 0.0008 * (throughput_tps - throughput_center)
        + rng.gauss(0, 1.25)
    )
    return round(min(100.0, max(0.0, modeled_ram)), 2)


def _percentile(sorted_values: list[float], fraction: float) -> float | None:
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * (
        position - lower
    )


def _metric_summary(values: list[float]) -> dict[str, float | None]:
    ordered = sorted(values)
    return {
        "minimum": min(ordered) if ordered else None,
        "maximum": max(ordered) if ordered else None,
        "median": statistics.median(ordered) if ordered else None,
        "p05": _percentile(ordered, 0.05),
        "p95": _percentile(ordered, 0.95),
        "p99": _percentile(ordered, 0.99),
    }


def validate_historical_dataset(
    database_path: str | Path,
    *,
    expected_start_utc: datetime,
    expected_days: int = DEFAULT_DAYS,
) -> dict[str, Any]:
    """Validate persisted timestamps, origin, distribution, metrics and size."""
    path = Path(database_path)
    start_utc = expected_start_utc.astimezone(timezone.utc)
    end_utc = start_utc + timedelta(days=expected_days)
    expected_last = end_utc - timedelta(seconds=1)
    expected_count = expected_days * 24 * 60 * 60
    metric_values: dict[str, list[float]] = {
        "cpu_utilization_pct": [],
        "ram_utilization_pct": [],
        "transaction_throughput_tps": [],
    }
    session_distribution: dict[str, int] = {}
    day_type_distribution: dict[str, int] = {}
    missing_timestamps = 0
    duplicate_timestamps = 0
    non_one_second_intervals = 0
    first_timestamp: datetime | None = None
    last_timestamp: datetime | None = None
    previous_epoch: int | None = None
    observed_rows = 0
    invalid_origin_count = 0
    unexpected_timestamps = 0

    with sqlite3.connect(path) as connection:
        metadata = connection.execute(
            """
            SELECT dataset_id, origin, simulation_only, start_timestamp_utc,
                   end_exclusive_timestamp_utc, sample_interval_seconds,
                   expected_sample_count, seed
            FROM historical_dataset_metadata
            WHERE singleton_id = 1
            """
        ).fetchone()
        cursor = connection.execute(
            """
            SELECT timestamp_utc, cpu_utilization_pct, ram_utilization_pct,
                   transaction_throughput_tps,
                   json_extract(workload_context_json, '$.session_phase'),
                   json_extract(workload_context_json, '$.weekday_or_weekend'),
                   json_extract(workload_context_json, '$.data_origin'),
                   json_extract(workload_context_json, '$.dataset_id'),
                   json_extract(workload_context_json, '$.simulation_only')
            FROM telemetry_samples
            ORDER BY timestamp_utc
            """
        )
        for row in cursor:
            timestamp = datetime.fromisoformat(row[0]).astimezone(timezone.utc)
            epoch_second = int(timestamp.timestamp())
            if first_timestamp is None:
                first_timestamp = timestamp
            if not start_utc <= timestamp < end_utc:
                unexpected_timestamps += 1
            if previous_epoch is not None:
                interval = epoch_second - previous_epoch
                if interval > 1:
                    missing_timestamps += interval - 1
                if interval == 0:
                    duplicate_timestamps += 1
                if interval != 1:
                    non_one_second_intervals += 1
            previous_epoch = epoch_second
            last_timestamp = timestamp
            observed_rows += 1
            metric_values["cpu_utilization_pct"].append(float(row[1]))
            metric_values["ram_utilization_pct"].append(float(row[2]))
            metric_values["transaction_throughput_tps"].append(float(row[3]))
            phase = str(row[4])
            day_type = str(row[5])
            session_distribution[phase] = session_distribution.get(phase, 0) + 1
            day_type_distribution[day_type] = (
                day_type_distribution.get(day_type, 0) + 1
            )
            if (
                row[6] != "historical_synthetic"
                or metadata is None
                or row[7] != metadata[0]
                or row[8] != 1
            ):
                invalid_origin_count += 1
        if first_timestamp is None:
            missing_timestamps = expected_count
        else:
            missing_timestamps += max(
                0, int((first_timestamp - start_utc).total_seconds())
            )
            if last_timestamp is not None:
                missing_timestamps += max(
                    0, int((expected_last - last_timestamp).total_seconds())
                )

    complete = (
        observed_rows == expected_count
        and first_timestamp == start_utc
        and last_timestamp == expected_last
        and missing_timestamps == 0
        and duplicate_timestamps == 0
        and non_one_second_intervals == 0
        and invalid_origin_count == 0
        and unexpected_timestamps == 0
        and metadata is not None
        and metadata[1] == "historical_synthetic"
        and metadata[2] == 1
        and metadata[3] == start_utc.isoformat()
        and metadata[4] == end_utc.isoformat()
        and metadata[5] == 1
        and metadata[6] == expected_count
    )
    return {
        "complete": complete,
        "dataset_id": metadata[0] if metadata else None,
        "origin": metadata[1] if metadata else None,
        "simulation_only": bool(metadata[2]) if metadata else None,
        "timezone": "Asia/Kolkata",
        "sample_interval_seconds": 1,
        "expected_sample_count": expected_count,
        "sample_count": observed_rows,
        "earliest_timestamp_utc": (
            first_timestamp.isoformat() if first_timestamp else None
        ),
        "latest_timestamp_utc": (
            last_timestamp.isoformat() if last_timestamp else None
        ),
        "end_exclusive_timestamp_utc": end_utc.isoformat(),
        "missing_timestamps": missing_timestamps,
        "duplicate_timestamps": duplicate_timestamps,
        "non_one_second_intervals": non_one_second_intervals,
        "invalid_origin_count": invalid_origin_count,
        "unexpected_timestamps": unexpected_timestamps,
        "session_distribution": dict(sorted(session_distribution.items())),
        "weekday_weekend_distribution": dict(sorted(day_type_distribution.items())),
        "metrics": {
            key: _metric_summary(values)
            for key, values in metric_values.items()
        },
        "metric_correlations": {
            "cpu_ram": statistics.correlation(
                metric_values["cpu_utilization_pct"],
                metric_values["ram_utilization_pct"],
            )
            if observed_rows > 1
            else None,
            "cpu_throughput": statistics.correlation(
                metric_values["cpu_utilization_pct"],
                metric_values["transaction_throughput_tps"],
            )
            if observed_rows > 1
            else None,
            "ram_throughput": statistics.correlation(
                metric_values["ram_utilization_pct"],
                metric_values["transaction_throughput_tps"],
            )
            if observed_rows > 1
            else None,
        },
        "database_size_bytes": path.stat().st_size,
    }


def generate_historical_dataset(
    database_path: str | Path = DEFAULT_OUTPUT,
    *,
    start: datetime = DEFAULT_START,
    days: int = DEFAULT_DAYS,
    seed: int = DEFAULT_SEED,
    market_sessions: tuple[SessionWindow, ...] | None = None,
    live_database_path: str | Path = "data/telemetry.db",
    simulation_database_path: str | Path = "data/simulation_60x.db",
    overwrite: bool = False,
    analyze_15m: bool = False,
) -> dict[str, Any]:
    """Generate an isolated deterministic synthetic dataset at one sample/second."""
    if days < 1:
        raise ValueError("days must be at least 1.")
    if seed < 0:
        raise ValueError("seed must be non-negative.")
    if start.tzinfo is None or start.utcoffset() is None:
        raise ValueError("start must be timezone-aware.")
    start_utc = start.astimezone(timezone.utc)
    if start_utc.microsecond:
        raise ValueError("start must be aligned to a whole second.")

    path = Path(database_path)
    if path.resolve() == Path(live_database_path).resolve():
        raise ValueError("Historical output must not use the live telemetry database.")
    if path.resolve() == Path(simulation_database_path).resolve():
        raise ValueError(
            "Historical output must not use the accelerated simulation database."
        )
    if path.exists():
        if not overwrite:
            raise FileExistsError(
                f"Refusing to overwrite existing historical dataset: {path}"
            )
        if not path.is_file():
            raise IsADirectoryError(path)
        path.unlink()

    sessions = market_sessions or load_config().market_sessions
    dataset_id = (
        f"historical-synthetic-v1-{start_utc:%Y%m%dT%H%M%S}-seed-{seed}"
    )
    end_utc = start_utc + timedelta(days=days)
    expected_count = days * 24 * 60 * 60
    initialize_database(path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE historical_dataset_metadata (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                dataset_id TEXT NOT NULL,
                origin TEXT NOT NULL CHECK (origin = 'historical_synthetic'),
                simulation_only INTEGER NOT NULL CHECK (simulation_only = 1),
                start_timestamp_utc TEXT NOT NULL,
                end_exclusive_timestamp_utc TEXT NOT NULL,
                sample_interval_seconds INTEGER NOT NULL CHECK (
                    sample_interval_seconds = 1
                ),
                expected_sample_count INTEGER NOT NULL,
                seed INTEGER NOT NULL,
                market_sessions_json TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO historical_dataset_metadata (
                singleton_id, dataset_id, origin, simulation_only,
                start_timestamp_utc, end_exclusive_timestamp_utc,
                sample_interval_seconds, expected_sample_count, seed,
                market_sessions_json
            ) VALUES (1, ?, 'historical_synthetic', 1, ?, ?, 1, ?, ?, ?)
            """,
            (
                dataset_id,
                start_utc.isoformat(),
                end_utc.isoformat(),
                expected_count,
                seed,
                json.dumps(
                    [session.label for session in sessions],
                    separators=(",", ":"),
                ),
            ),
        )

    rng = random.Random(seed)
    rows: list[tuple[str, str, float, float, int, str]] = []
    with sqlite3.connect(path) as connection:
        for index in range(expected_count):
            timestamp = start_utc + timedelta(seconds=index)
            sample = generate_sample(timestamp, sessions, rng=rng)
            context = dict(sample.workload_context)
            phase = str(context["session_phase"])
            ram_pct = _ram_with_load_correlation(
                phase,
                sample.cpu_utilization_pct,
                sample.transaction_throughput_tps,
                sample.ram_utilization_pct,
                rng,
            )
            context.update(
                {
                    "data_origin": "historical_synthetic",
                    "dataset_id": dataset_id,
                    "simulation_only": True,
                    "ram_model": (
                        "generator RAM plus correlated CPU and TPS residuals "
                        "and deterministic seeded noise"
                    ),
                }
            )
            rows.append(
                (
                    sample.timestamp.isoformat(),
                    sample.source_label,
                    sample.cpu_utilization_pct,
                    ram_pct,
                    sample.transaction_throughput_tps,
                    json.dumps(context, sort_keys=True, separators=(",", ":")),
                )
            )
            if len(rows) == INSERT_BATCH_SIZE:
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
                rows.clear()
        if rows:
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

    report = validate_historical_dataset(
        path,
        expected_start_utc=start_utc,
        expected_days=days,
    )
    if analyze_15m:
        processed = process_completed_windows(path, now=end_utc)
        with sqlite3.connect(path) as connection:
            status_counts = dict(
                connection.execute(
                    """
                    SELECT status, COUNT(*) FROM anomaly_analysis_15m
                    GROUP BY status ORDER BY status
                    """
                ).fetchall()
            )
        report["offline_15m_analysis"] = {
            "processed_windows": processed,
            "status_counts": status_counts,
            "source": "historical_synthetic",
            "accuracy_metrics": None,
            "note": (
                "Unlabeled synthetic history supports offline coverage and "
                "session-path validation; it does not provide labeled "
                "incident accuracy metrics."
            ),
        }
        report["database_size_bytes"] = path.stat().st_size
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Generate a separate, deterministic seven-day synthetic telemetry "
            "SQLite database."
        )
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Output SQLite database (default: {DEFAULT_OUTPUT}).",
    )
    parser.add_argument(
        "--start",
        type=_parse_aware_datetime,
        default=DEFAULT_START,
        help=(
            "Inclusive ISO-8601 start timestamp with timezone "
            "(default: 2026-10-26T00:00:00+05:30)."
        ),
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS,
        help="Dataset length in complete days (default: 7).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Deterministic random seed (default: {DEFAULT_SEED}).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace the exact output file if it already exists.",
    )
    parser.add_argument(
        "--analyze-15m",
        action="store_true",
        help=(
            "Run and persist offline 15-minute windows in this historical "
            "database; never uses the live database."
        ),
    )
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days must be at least 1.")
    try:
        config = load_config()
        report = generate_historical_dataset(
            args.output,
            start=args.start,
            days=args.days,
            seed=args.seed,
            market_sessions=config.market_sessions,
            live_database_path=config.database_path,
            simulation_database_path=config.simulation_database_path,
            overwrite=args.overwrite,
            analyze_15m=args.analyze_15m,
        )
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
