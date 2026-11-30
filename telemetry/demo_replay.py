"""Prepare an isolated accelerated demo database from generated history."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sqlite3
from dataclasses import replace

from telemetry.bucket_analysis import process_completed_bucket_windows
from telemetry.config import load_config
from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.generator import generate_sample
from telemetry.market_calendar_2026 import load_2026_market_calendar
from telemetry.storage import (
    initialize_simulation_database,
    load_market_calendar_dates,
    load_detector_runtime_state,
    seed_detector_state,
)
from telemetry.worker import process_sample


def _worker_detector(database_path: Path, config) -> CpuAnomalyDetector:
    seed_detector_state(
        database_path,
        build_reference_baselines(
            config.market_sessions,
            calendar_dates=load_market_calendar_dates(database_path),
            calendar_source="persisted market_calendar_dates",
        ),
    )
    (
        baseline,
        residual_history,
        detector_configuration,
        baseline_quarantine,
        last_evaluation_timestamps,
        suspect_residual_history,
    ) = load_detector_runtime_state(database_path)
    return CpuAnomalyDetector(
        baseline,
        residual_history=residual_history,
        configuration=detector_configuration,
        baseline_quarantine=baseline_quarantine,
        last_evaluation_timestamps=last_evaluation_timestamps,
        suspect_residual_history=suspect_residual_history,
    )


def _replay_samples(
    database_path: Path,
    detector: CpuAnomalyDetector,
    config,
    *,
    start_utc: datetime,
    end_utc: datetime,
    rng: random.Random,
    simulation_speed: int,
) -> int:
    rows = 0
    for offset in range(int((end_utc - start_utc).total_seconds())):
        sample = generate_sample(
            start_utc + timedelta(seconds=offset),
            config.market_sessions,
            rng=rng,
        )
        sample = replace(
            sample,
            workload_context={
                **sample.workload_context,
                "data_origin": "accelerated_simulation",
                "simulation_only": True,
                "demo_history": True,
                "simulation_speed": simulation_speed,
            },
        )
        process_sample(
            database_path,
            detector,
            sample,
            simulation_speed=simulation_speed,
        )
        rows += 1
    return rows


def prepare_demo_database(
    database_path: str | Path,
    *,
    start: datetime,
    days: int,
    seed: int,
    simulation_speed: int = 60,
) -> dict[str, object]:
    """Generate sample history, then finalize it with the normal bucket path."""
    if start.tzinfo is None or start.utcoffset() is None:
        raise ValueError("start must be timezone-aware.")
    if start.microsecond or days < 1:
        raise ValueError("start must be whole-second aligned and days must be positive.")
    if simulation_speed <= 1:
        raise ValueError("simulation_speed must be above 1.")

    path = Path(database_path)
    if path.exists():
        raise FileExistsError(f"Refusing to overwrite demo database: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    initialize_simulation_database(path, simulation_speed)
    load_2026_market_calendar(path)
    config = load_config()
    rng = random.Random(seed)
    start_utc = start.astimezone(timezone.utc)
    end_utc = start_utc + timedelta(days=days)
    detector = _worker_detector(path, config)
    rows = _replay_samples(
        path,
        detector,
        config,
        start_utc=start_utc,
        end_utc=end_utc,
        rng=rng,
        simulation_speed=simulation_speed,
    )

    finalized = process_completed_bucket_windows(
        path,
        now=end_utc + timedelta(seconds=1),
    )
    with sqlite3.connect(path) as connection:
        bucket_count = connection.execute(
            "SELECT COUNT(*) FROM telemetry_buckets_15m"
        ).fetchone()[0]
        ready_count = connection.execute(
            """
            SELECT COUNT(*) FROM metric_bucket_decisions_15m
            WHERE readiness_state = 'BASELINE_READY'
            """
        ).fetchone()[0]
    return {
        "database": str(path),
        "data_origin": "accelerated_simulation",
        "simulation_only": True,
        "start_utc": start_utc.isoformat(),
        "end_exclusive_utc": end_utc.isoformat(),
        "days": days,
        "sample_count": rows,
        "finalized_bucket_count": finalized,
        "persisted_bucket_count": bucket_count,
        "baseline_ready_metric_decisions": ready_count,
        "seed": seed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--seed", type=int, default=1142026)
    args = parser.parse_args()
    start = datetime.fromisoformat(args.start)
    report = prepare_demo_database(
        args.output,
        start=start,
        days=args.days,
        seed=args.seed,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
