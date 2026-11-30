"""Run the independent, continuous synthetic telemetry worker."""

import argparse
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import random
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from typing import TypeVar

from telemetry.bucket_analysis import (
    load_market_calendar_csv,
    process_completed_bucket_windows,
)
from telemetry.bucket_scoring import scoring_config_from_environment
from telemetry.clock import ANALYSIS_WINDOW_SECONDS, SimulationClock
from telemetry.config import WorkerConfig, load_config
from telemetry.detector import (
    CpuAnomalyDetector,
    DetectionResult,
    build_reference_baselines,
)
from telemetry.experimental_shadow import (
    baseline_database_path,
    shadow_enabled,
    start_shadow_analysis_scheduler,
)
from telemetry.generator import TelemetrySample, generate_sample
from telemetry.market_calendar_2026 import load_2026_market_calendar
from telemetry.phase11_18_live import process_phase11_18_live_sample
from telemetry.storage import (
    initialize_database,
    load_market_calendar_dates,
    load_detector_runtime_state,
    initialize_simulation_database,
    poll_demo_injection,
    poll_metric_demo_injection,
    record_demo_injected_sample,
    record_metric_demo_injected_sample,
    save_sample_and_detection,
    seed_detector_state,
)
from telemetry.short_window import process_completed_short_windows

LOGGER = logging.getLogger(__name__)
_Result = TypeVar("_Result")


def _retry_database_operation(
    operation: Callable[[], _Result], description: str
) -> _Result:
    retry_delay = 0.25
    while True:
        try:
            return operation()
        except sqlite3.Error:
            LOGGER.exception(
                "%s failed; retrying in %.2f seconds.",
                description,
                retry_delay,
            )
            time.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 5.0)


def _reject_historical_database(database_path: Path) -> None:
    if not database_path.is_file():
        return
    uri = f"{database_path.resolve().as_uri()}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=5) as connection:
        isolated_datasets = {
            row[0]
            for row in connection.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table'
                  AND name IN (
                      'historical_dataset_metadata',
                      'simulation_mode_metadata'
                  )
                """
            )
        }
    if "historical_dataset_metadata" in isolated_datasets:
        raise ValueError(
            "The worker cannot use an isolated historical synthetic database."
        )
    if "simulation_mode_metadata" in isolated_datasets:
        raise ValueError(
            "The real-time worker cannot use an accelerated simulation database."
        )


def _initial_simulation_time(database_path: Path, interval: float) -> datetime:
    with sqlite3.connect(database_path, timeout=5) as connection:
        row = connection.execute(
            "SELECT timestamp_utc FROM telemetry_samples "
            "ORDER BY timestamp_utc DESC LIMIT 1"
        ).fetchone()
    if row is not None:
        latest = datetime.fromisoformat(row[0])
        if latest.tzinfo is None or latest.utcoffset() is None:
            raise ValueError("The simulation database has a naive sample timestamp.")
        return latest.astimezone(timezone.utc) + timedelta(seconds=interval)

    now_epoch = datetime.now(timezone.utc).timestamp()
    aligned_epoch = int(now_epoch // ANALYSIS_WINDOW_SECONDS) * ANALYSIS_WINDOW_SECONDS
    return datetime.fromtimestamp(aligned_epoch, timezone.utc)


def start_15m_analysis_scheduler(
    database_path: Path,
    minimum_coverage: float,
    clock: SimulationClock | None = None,
    on_completed_boundary: Callable[[], None] | None = None,
) -> tuple[threading.Event, threading.Thread]:
    stop_event = threading.Event()
    shared_clock = clock or SimulationClock(1, 1)

    def run() -> None:
        last_processed_boundary: int | None = None
        while not stop_event.is_set():
            try:
                with sqlite3.connect(database_path, timeout=5) as connection:
                    row = connection.execute(
                        "SELECT timestamp_utc FROM telemetry_samples "
                        "ORDER BY timestamp_utc DESC LIMIT 1"
                    ).fetchone()
                if row is not None:
                    latest_sample = datetime.fromisoformat(row[0])
                    if latest_sample.tzinfo is None:
                        raise ValueError(
                            "Latest telemetry timestamp must include a timezone."
                        )
                    safe_now = min(
                        shared_clock.now(),
                        latest_sample.astimezone(timezone.utc)
                        + timedelta(seconds=shared_clock.sample_interval_seconds),
                    )
                    process_completed_short_windows(
                        database_path,
                        now=safe_now,
                        minimum_coverage=minimum_coverage,
                        only_latest=True,
                    )
                    completed_boundary = int(
                        safe_now.timestamp() // ANALYSIS_WINDOW_SECONDS
                    ) * ANALYSIS_WINDOW_SECONDS
                    if (
                        completed_boundary > 0
                        and completed_boundary != last_processed_boundary
                    ):
                        process_completed_bucket_windows(
                            database_path,
                            now=safe_now,
                            minimum_coverage=minimum_coverage,
                        )
                        if on_completed_boundary is not None:
                            on_completed_boundary()
                        last_processed_boundary = completed_boundary
                next_boundary = (
                    int(shared_clock.now().timestamp() // 300)
                    + 1
                ) * 300
                shared_clock.wait_until(
                    datetime.fromtimestamp(next_boundary, timezone.utc),
                    stop_event,
                )
            except Exception:
                LOGGER.exception("15-minute telemetry analysis cycle failed.")
                stop_event.wait(0.25)

    thread = threading.Thread(
        target=run,
        name="telemetry-analysis-15m",
        daemon=True,
    )
    thread.start()
    return stop_event, thread


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate and persist synthetic NSE_SIM telemetry once per second."
    )
    parser.add_argument(
        "--database",
        type=Path,
        help="SQLite database path (overrides the mode-specific configured path).",
    )
    parser.add_argument(
        "--anomaly-start-sample",
        type=int,
        help="1-based sample number at which the controlled CPU anomaly begins.",
    )
    parser.add_argument(
        "--anomaly-duration-samples",
        type=int,
        default=10,
        help="Number of consecutive samples in the anomaly window (default: 10).",
    )
    parser.add_argument(
        "--anomaly-cpu-pct",
        type=float,
        default=95.0,
        help="CPU utilization to emit during the anomaly window (default: 95).",
    )
    parser.add_argument(
        "--simulation-start-utc",
        help=(
            "Demo-only ISO-8601 start timestamp for an accelerated simulation "
            "(requires TELEMETRY_SIMULATION_SPEED=60)."
        ),
    )
    return parser


def process_sample(
    database_path: Path,
    detector: CpuAnomalyDetector,
    sample: TelemetrySample,
    *,
    simulation_speed: int = 1,
    on_persisted: Callable[[], None] | None = None,
) -> DetectionResult:
    detection = detector.evaluate(sample)
    if (
        not detection.is_anomaly
        and sample.workload_context.get("anomaly_injected") is not True
    ):
        detector.update_baseline(sample, detection)
    inserted = _retry_database_operation(
        lambda: save_sample_and_detection(
            database_path, sample, detection, detector
        ),
        f"Persisting telemetry sample {sample.timestamp.isoformat()}",
    )
    if inserted and simulation_speed == 1:
        LOGGER.info("Persisted telemetry sample %s.", sample.timestamp.isoformat())
    elif inserted and simulation_speed > 1:
        LOGGER.debug("Persisted accelerated sample %s.", sample.timestamp.isoformat())
    if inserted and on_persisted is not None:
        on_persisted()
    else:
        if not inserted:
            LOGGER.warning(
                "Telemetry sample %s was already persisted; duplicate skipped.",
                sample.timestamp.isoformat(),
            )
    return detection


def run_worker(
    config: WorkerConfig,
    database_path: Path,
    *,
    anomaly_start_sample: int | None = None,
    anomaly_duration_samples: int = 10,
    anomaly_cpu_pct: float = 95.0,
    stop_event: threading.Event | None = None,
    simulation_clock: SimulationClock | None = None,
) -> int:
    LOGGER.info("Initializing telemetry worker for database %s.", database_path)
    try:
        if config.simulation_speed == 1:
            _reject_historical_database(database_path)
            _retry_database_operation(
                lambda: initialize_database(database_path),
                "Initializing telemetry database",
            )
        else:
            if Path(config.database_path).resolve() == database_path.resolve():
                raise ValueError(
                    "Accelerated simulation cannot write to the real-time database."
                )
            _retry_database_operation(
                lambda: initialize_simulation_database(
                    database_path, config.simulation_speed
                ),
                "Initializing accelerated simulation database",
            )
        if config.market_calendar_path is None:
            calendar_rows = load_2026_market_calendar(database_path)
            LOGGER.info(
                "Loaded %d explicit 2026 market calendar dates from the "
                "user-provided NSE/BSE holiday list.",
                calendar_rows,
            )
        else:
            calendar_rows = load_market_calendar_csv(
                database_path, config.market_calendar_path
            )
            LOGGER.info(
                "Loaded %d market calendar rows from %s.",
                calendar_rows,
                config.market_calendar_path,
            )
        _retry_database_operation(
            lambda: seed_detector_state(
                database_path,
                build_reference_baselines(
                    config.market_sessions,
                    calendar_dates=load_market_calendar_dates(database_path),
                    calendar_source="persisted market_calendar_dates",
                ),
            ),
            "Seeding detector reference state",
        )
        (
            baseline,
            residual_history,
            detector_configuration,
            baseline_quarantine,
            last_evaluation_timestamps,
            suspect_residual_history,
        ) = _retry_database_operation(
            lambda: load_detector_runtime_state(database_path),
            "Loading persisted detector state",
        )
        detector = CpuAnomalyDetector(
            baseline,
            residual_history=residual_history,
            configuration=detector_configuration,
            baseline_quarantine=baseline_quarantine,
            last_evaluation_timestamps=last_evaluation_timestamps,
            suspect_residual_history=suspect_residual_history,
        )
        if simulation_clock is None:
            initial_time = (
                _initial_simulation_time(
                    database_path, config.sample_interval_seconds
                )
                if config.simulation_speed > 1
                else None
            )
            clock = SimulationClock(
                config.simulation_speed,
                config.sample_interval_seconds,
                initial_time=initial_time,
            )
        else:
            if simulation_clock.speed != config.simulation_speed:
                raise ValueError(
                    "Injected simulation clock speed does not match configuration."
                )
            clock = simulation_clock
    except Exception:
        LOGGER.exception(
            "Telemetry worker could not initialize database %s.", database_path
        )
        raise

    scoring_config = scoring_config_from_environment()
    scoring_status = (
        "PENDING_CONFIGURATION"
        if scoring_config.score_threshold is None
        else f"threshold={scoring_config.score_threshold:g}"
    )
    shadow_stop, shadow_trigger, shadow_thread = start_shadow_analysis_scheduler(
        database_path
    )
    if not shadow_enabled():
        LOGGER.info(
            "Phase 11.10 demo comparison is disabled; set "
            "PHASE11_15_ENABLE_DEMO=1 to enable it."
        )
    analysis_stop, analysis_thread = start_15m_analysis_scheduler(
        database_path,
        config.minimum_analysis_coverage,
        clock,
        on_completed_boundary=shadow_trigger.set,
    )
    mode_label = (
        "REAL-TIME"
        if config.simulation_speed == 1
        else f"ACCELERATED SIMULATION ({config.simulation_speed}x)"
    )
    LOGGER.info(
        "Telemetry worker started; mode=%s; database=%s; "
        "sample_interval=%.3fs simulated; timezone=Asia/Kolkata.",
        mode_label,
        database_path,
        config.sample_interval_seconds,
    )
    print(
        f"Starting NSE_SIM {mode_label} telemetry worker; database={database_path}; "
        "timezone=Asia/Kolkata; per-second detector is diagnostic; "
        f"official CPU bucket scoring={scoring_status}; "
        "Press Ctrl+C to stop.",
        flush=True,
    )
    rng = random.Random()
    sample_number = 0
    phase11_18_baseline = baseline_database_path()
    worker_stop = stop_event or threading.Event()
    next_sample_at = time.monotonic()
    last_whole_second_sample: datetime | None = None
    if config.simulation_speed == 1 and config.sample_interval_seconds >= 1:
        with sqlite3.connect(database_path, timeout=5) as connection:
            row = connection.execute(
                "SELECT timestamp_utc FROM telemetry_samples "
                "ORDER BY timestamp_utc DESC LIMIT 1"
            ).fetchone()
        if row is not None:
            last_whole_second_sample = datetime.fromisoformat(row[0])
    if (
        threading.current_thread() is threading.main_thread()
        and hasattr(signal, "SIGBREAK")
    ):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)

    try:
        while not worker_stop.is_set():
            sample_number += 1
            cli_anomaly = (
                anomaly_start_sample is not None
                and anomaly_start_sample
                <= sample_number
                < anomaly_start_sample + anomaly_duration_samples
            )
            sample_timestamp = clock.sample_timestamp()
            if config.simulation_speed == 1 and config.sample_interval_seconds >= 1:
                sample_timestamp = sample_timestamp.replace(microsecond=0)
                if (
                    last_whole_second_sample is not None
                    and sample_timestamp <= last_whole_second_sample
                ):
                    sample_timestamp = last_whole_second_sample + timedelta(
                        seconds=1
                    )
                last_whole_second_sample = sample_timestamp
            sample = generate_sample(
                sample_timestamp,
                config.market_sessions,
                rng=rng,
                anomaly=cli_anomaly,
                anomaly_cpu_pct=anomaly_cpu_pct,
            )
            if config.simulation_speed > 1:
                sample = replace(
                    sample,
                    workload_context={
                        **sample.workload_context,
                        "data_origin": "accelerated_simulation",
                        "simulation_speed": config.simulation_speed,
                    },
                )
            demo_injection = None
            metric_demo_injection = None
            if not cli_anomaly:
                demo_injection = _retry_database_operation(
                    lambda: poll_demo_injection(database_path),
                    "Checking demo-injection state",
                )
                if demo_injection is None:
                    metric_demo_injection = _retry_database_operation(
                        lambda: poll_metric_demo_injection(
                            database_path, sample.timestamp
                        ),
                        "Checking metric demo-injection state",
                    )
            if demo_injection is not None:
                context = {
                    **sample.workload_context,
                    "anomaly_injected": True,
                    "demo_injection_id": demo_injection["injection_id"],
                }
                sample = replace(
                    sample,
                    cpu_utilization_pct=round(
                        min(
                            100.0,
                            sample.cpu_utilization_pct
                            + demo_injection["cpu_deviation_pct"],
                        ),
                        2,
                    ),
                    workload_context=context,
                )
            elif metric_demo_injection is not None:
                targets = metric_demo_injection["metric_targets"]
                context = {
                    **sample.workload_context,
                    "anomaly_injected": True,
                    "demo_injection_id": metric_demo_injection["injection_id"],
                    "demo_injection_metrics": json.dumps(targets, sort_keys=True),
                }
                sample = replace(
                    sample,
                    cpu_utilization_pct=(
                        float(targets["cpu"]["target_value"])
                        if "cpu" in targets
                        else sample.cpu_utilization_pct
                    ),
                    ram_utilization_pct=(
                        float(targets["ram"]["target_value"])
                        if "ram" in targets
                        else sample.ram_utilization_pct
                    ),
                    transaction_throughput_tps=(
                        int(targets["tps"]["target_value"])
                        if "tps" in targets
                        else sample.transaction_throughput_tps
                    ),
                    workload_context=context,
                )
            detection = process_sample(
                database_path,
                detector,
                sample,
                simulation_speed=config.simulation_speed,
                on_persisted=clock.sample_persisted,
            )
            if (
                demo_injection is not None
                and sample.workload_context.get("demo_injection_id")
                == demo_injection["injection_id"]
            ):
                _retry_database_operation(
                    lambda: record_demo_injected_sample(
                        database_path,
                        demo_injection["injection_id"],
                        sample.timestamp.isoformat(),
                    ),
                    "Recording demo-injected sample",
                )
            elif (
                metric_demo_injection is not None
                and sample.workload_context.get("demo_injection_id")
                == metric_demo_injection["injection_id"]
            ):
                _retry_database_operation(
                    lambda: record_metric_demo_injected_sample(
                        database_path,
                        metric_demo_injection["injection_id"],
                        sample.timestamp.isoformat(),
                        config.sample_interval_seconds,
                    ),
                    "Recording metric demo-injected sample",
                )
            if (
                config.simulation_speed == 60
                and phase11_18_baseline is not None
                and sample.timestamp.second % 15 == 0
            ):
                try:
                    process_phase11_18_live_sample(
                        database_path, phase11_18_baseline, sample.timestamp
                    )
                except (OSError, sqlite3.Error, RuntimeError, ValueError):
                    LOGGER.exception(
                        "Phase 11.18 live evaluation failed at %s; "
                        "the telemetry worker will continue.",
                        sample.timestamp.isoformat(),
                    )
            if config.simulation_speed == 1:
                print(
                    json.dumps(
                        {
                            "timestamp_utc": sample.timestamp.isoformat(),
                            "source": sample.source_label,
                            "cpu_utilization_pct": sample.cpu_utilization_pct,
                            "ram_utilization_pct": sample.ram_utilization_pct,
                            "transaction_throughput_tps": (
                                sample.transaction_throughput_tps
                            ),
                            "workload_context": sample.workload_context,
                            "cpu_detection": {
                                "expected_cpu_pct": detection.expected_cpu_pct,
                                "residual_pct": detection.residual_pct,
                                "dynamic_threshold_pct": (
                                    detection.dynamic_threshold_pct
                                ),
                                "anomaly_score": detection.anomaly_score,
                                "severity": detection.severity,
                                "is_anomaly": detection.is_anomaly,
                                "explanation": detection.explanation,
                            },
                        },
                        sort_keys=True,
                    ),
                    flush=True,
                )
            elif sample_number % config.simulation_speed == 0:
                LOGGER.info(
                    "Persisted %d accelerated samples; latest simulated timestamp=%s.",
                    sample_number,
                    sample.timestamp.isoformat(),
                )
            next_sample_at += (
                config.sample_interval_seconds / config.simulation_speed
            )
            remaining = next_sample_at - time.monotonic()
            if remaining <= 0:
                LOGGER.warning(
                    "Sample processing exceeded the %.3f-second cadence; "
                    "skipping catch-up bursts.",
                    config.sample_interval_seconds / config.simulation_speed,
                )
                next_sample_at = time.monotonic()
            time.sleep(max(0, next_sample_at - time.monotonic()))
        LOGGER.info(
            "Telemetry worker stopped by request after %d samples.", sample_number
        )
    except KeyboardInterrupt:
        LOGGER.info("Telemetry worker stopped by user after %d samples.", sample_number)
        print(
            f"\nWorker stopped after {sample_number} samples.",
            file=sys.stdout,
            flush=True,
        )
    except Exception:
        LOGGER.exception("Telemetry worker stopped after an unrecoverable error.")
        raise
    finally:
        analysis_stop.set()
        shadow_stop.set()
        shadow_trigger.set()
        analysis_thread.join(timeout=1)
        shadow_thread.join(timeout=2)
        LOGGER.info("Telemetry worker shutdown complete.")
    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args()
    if args.anomaly_start_sample is not None and args.anomaly_start_sample < 1:
        parser.error("--anomaly-start-sample must be at least 1.")
    if args.anomaly_duration_samples < 1:
        parser.error("--anomaly-duration-samples must be at least 1.")
    if not 0 <= args.anomaly_cpu_pct <= 100:
        parser.error("--anomaly-cpu-pct must be between 0 and 100.")

    try:
        config = load_config()
    except ValueError as error:
        parser.error(str(error))

    simulation_clock = None
    if args.simulation_start_utc:
        if config.simulation_speed != 60:
            parser.error("--simulation-start-utc requires simulation speed 60.")
        try:
            initial_time = datetime.fromisoformat(
                args.simulation_start_utc.replace("Z", "+00:00")
            )
            if initial_time.tzinfo is None or initial_time.utcoffset() is None:
                raise ValueError("timestamp must include a timezone")
            simulation_clock = SimulationClock(
                config.simulation_speed,
                config.sample_interval_seconds,
                initial_time=initial_time,
            )
        except ValueError as error:
            parser.error(f"Invalid --simulation-start-utc: {error}")

    database_path = args.database or Path(config.database_path)
    if args.database is None:
        database_path = Path(config.active_database_path)
    return run_worker(
        config,
        database_path,
        anomaly_start_sample=args.anomaly_start_sample,
        anomaly_duration_samples=args.anomaly_duration_samples,
        anomaly_cpu_pct=args.anomaly_cpu_pct,
        simulation_clock=simulation_clock,
    )


if __name__ == "__main__":
    raise SystemExit(main())
