import sqlite3
import threading
import time
from datetime import datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.bucket_analysis import record_market_calendar_day
from telemetry.clock import SimulationClock
from telemetry.config import SessionWindow, WorkerConfig
from telemetry.generator import generate_sample
from telemetry.storage import (
    initialize_simulation_database,
    poll_demo_injection,
    start_demo_injection,
)
from telemetry.worker import run_worker

SIMULATION_START = datetime(2025, 1, 6, 5, 0, tzinfo=timezone.utc)
IST = ZoneInfo("Asia/Kolkata")


def _simulation_config(tmp_path: Path) -> tuple[WorkerConfig, Path]:
    live_database = tmp_path / "live.db"
    simulation_database = tmp_path / "simulation.db"
    calendar_path = tmp_path / "market-calendar.csv"
    today = datetime.now(timezone.utc).astimezone(IST).date()
    calendar_dates = {
        SIMULATION_START.astimezone(IST).date(),
    }
    current_date = today - timedelta(days=60)
    while current_date <= today + timedelta(days=2):
        calendar_dates.add(current_date)
        current_date += timedelta(days=1)
    calendar_rows = ["local_date,is_trading_day,calendar_source"]
    calendar_rows.extend(
        f"{day.isoformat()},{str(day.weekday() < 5).lower()},simulation-test"
        for day in sorted(calendar_dates)
    )
    calendar_path.write_text("\n".join(calendar_rows) + "\n", encoding="utf-8")
    config = WorkerConfig(
        database_path=str(live_database),
        sample_interval_seconds=1,
        market_sessions=(
            SessionWindow(
                datetime_time(9, 15),
                datetime_time(15, 30),
            ),
        ),
        simulation_speed=60,
        simulation_database_path=str(simulation_database),
        market_calendar_path=str(calendar_path),
    )
    return config, simulation_database


def test_simulation_clock_advances_only_after_persisted_samples() -> None:
    clock = SimulationClock(60, 1, initial_time=SIMULATION_START)

    assert clock.now() == SIMULATION_START
    assert clock.sample_timestamp() == SIMULATION_START
    clock.sample_persisted()
    assert clock.now() == SIMULATION_START + timedelta(seconds=1)


def test_simulation_timestamp_drives_market_session_transition(tmp_path) -> None:
    config, _ = _simulation_config(tmp_path)
    start = datetime(2025, 1, 6, 3, 44, 59, tzinfo=timezone.utc)
    clock = SimulationClock(60, 1, initial_time=start)

    before_open = generate_sample(clock.sample_timestamp(), config.market_sessions)
    clock.sample_persisted()
    at_open = generate_sample(clock.sample_timestamp(), config.market_sessions)

    assert before_open.workload_context["market_state"] == "closed"
    assert at_open.workload_context["market_state"] == "open"
    assert at_open.workload_context["session_phase"] == "opening"


def test_simulation_database_is_marked_and_speed_is_consistent(tmp_path) -> None:
    database_path = tmp_path / "simulation.db"
    initialize_simulation_database(database_path, 60)
    initialize_simulation_database(database_path, 60)

    with sqlite3.connect(database_path) as connection:
        metadata = connection.execute(
            "SELECT origin, simulation_speed FROM simulation_mode_metadata"
        ).fetchone()

    assert metadata == ("accelerated_simulation", 60)


def test_simulation_worker_restart_resumes_after_latest_sample(
    tmp_path, monkeypatch, capsys
) -> None:
    config, database_path = _simulation_config(tmp_path)
    clock = SimulationClock(60, 1, initial_time=SIMULATION_START)

    def interrupt_sleep(seconds: float) -> None:
        assert seconds >= 0
        raise KeyboardInterrupt

    monkeypatch.setattr("telemetry.worker.time.sleep", interrupt_sleep)
    run_worker(config, database_path, simulation_clock=clock)
    run_worker(config, database_path)
    capsys.readouterr()

    with sqlite3.connect(database_path) as connection:
        timestamps = [
            row[0]
            for row in connection.execute(
                "SELECT timestamp_utc FROM telemetry_samples ORDER BY timestamp_utc"
            )
        ]

    assert len(timestamps) == 2
    assert len(set(timestamps)) == 2
    assert [
        (datetime.fromisoformat(later) - datetime.fromisoformat(earlier)).total_seconds()
        for earlier, later in zip(timestamps, timestamps[1:])
    ] == [1]


def test_60x_worker_completes_and_detects_one_full_45_minute_period(
    tmp_path, capsys
) -> None:
    config, simulation_database = _simulation_config(tmp_path)
    clock = SimulationClock(60, 1, initial_time=SIMULATION_START)
    stop_event = threading.Event()
    worker_errors: list[BaseException] = []
    worker_results: list[int] = []

    def execute_worker() -> None:
        try:
            worker_results.append(
                run_worker(
                    config,
                    simulation_database,
                    anomaly_start_sample=1801,
                    anomaly_duration_samples=10,
                    stop_event=stop_event,
                    simulation_clock=clock,
                )
            )
        except BaseException as error:
            worker_errors.append(error)

    worker_thread = threading.Thread(target=execute_worker, daemon=True)
    started_at = time.perf_counter()
    worker_thread.start()
    target_end = SIMULATION_START + timedelta(minutes=45)
    analysis_row = None

    try:
        while time.perf_counter() - started_at < 75:
            try:
                with sqlite3.connect(simulation_database, timeout=1) as connection:
                    analysis_row = connection.execute(
                        """
                        SELECT bucket.bucket_start_utc, bucket.bucket_end_utc,
                               bucket.session_phase, bucket.slot_start_local,
                               bucket.sample_count, bucket.unique_second_count,
                               bucket.coverage_pct, bucket.injected_sample_count,
                               baseline.readiness_state,
                               baseline.selected_bucket_count,
                               decision.status, decision.score,
                               decision.scoring_version
                        FROM telemetry_buckets_15m AS bucket
                        JOIN cpu_bucket_baselines_15m AS baseline
                          ON baseline.data_origin = bucket.data_origin
                         AND baseline.target_bucket_start_utc =
                             bucket.bucket_start_utc
                        JOIN official_bucket_decisions_15m AS decision
                          ON decision.data_origin = bucket.data_origin
                         AND decision.bucket_start_utc = bucket.bucket_start_utc
                        WHERE bucket.data_origin = 'accelerated_simulation'
                          AND bucket.bucket_end_utc = ?
                        """,
                        (target_end.isoformat(),),
                    ).fetchone()
            except sqlite3.Error:
                analysis_row = None
            if analysis_row is not None:
                break
            time.sleep(0.1)
    finally:
        stop_event.set()
        worker_thread.join(timeout=5)

    elapsed_seconds = time.perf_counter() - started_at
    capsys.readouterr()
    assert not worker_thread.is_alive()
    assert not worker_errors
    assert worker_results == [0]
    assert analysis_row is not None
    (
        target_start,
        stored_target_end,
        session_phase,
        slot_start,
        target_count,
        unique_count,
        coverage,
        injected_count,
        readiness_state,
        baseline_count,
        official_status,
        score,
        scoring_version,
    ) = analysis_row
    assert (target_start, stored_target_end) == (
        (SIMULATION_START + timedelta(minutes=30)).isoformat(),
        target_end.isoformat(),
    )
    assert (session_phase, slot_start) == ("active_trading", "11:00")
    assert (target_count, unique_count, coverage) == (900, 900, 100)
    assert injected_count == 10
    assert readiness_state == "INSUFFICIENT_DATA"
    assert baseline_count == 0
    assert official_status == "INSUFFICIENT_DATA"
    assert score is None
    assert scoring_version.startswith("cpu-median-mad-v1")

    with TestClient(create_app(simulation_database)) as client:
        api_response = client.get(
            "/api/telemetry/15m",
            params={"trading_date": "2025-01-06", "session": "active_trading"},
        )
    assert api_response.status_code == 200
    api_item = api_response.json()["items"][0]
    assert api_item["target_end_utc"] == target_end.isoformat()
    assert api_item["data_origin"] == "accelerated_simulation"
    assert api_item["status"] == "INSUFFICIENT_DATA"

    with sqlite3.connect(simulation_database) as connection:
        total_sample_count, first_sample_timestamp = connection.execute(
            "SELECT COUNT(*), MIN(timestamp_utc) FROM telemetry_samples"
        ).fetchone()
        sample_count, observed_injected_count, flagged_count, injected_flagged_count = (
            connection.execute(
                """
                SELECT COUNT(*),
                       SUM(CASE WHEN json_extract(
                           sample.workload_context_json, '$.anomaly_injected'
                       ) = 1 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN observation.timestamp_utc IS NOT NULL
                           THEN 1 ELSE 0 END),
                       SUM(CASE WHEN observation.timestamp_utc IS NOT NULL
                           AND json_extract(
                               sample.workload_context_json,
                               '$.anomaly_injected'
                           ) = 1 THEN 1 ELSE 0 END)
                FROM telemetry_samples AS sample
                LEFT JOIN anomaly_observations AS observation
                  ON observation.timestamp_utc = sample.timestamp_utc
                WHERE sample.timestamp_utc >= ? AND sample.timestamp_utc < ?
                """,
                (target_start, stored_target_end),
            ).fetchone()
        )
        simulation_metadata = connection.execute(
            "SELECT origin, simulation_speed FROM simulation_mode_metadata"
        ).fetchone()

    assert sample_count == target_count
    assert total_sample_count >= 2700
    assert first_sample_timestamp == SIMULATION_START.isoformat()
    assert observed_injected_count == 10
    assert injected_flagged_count == observed_injected_count
    assert simulation_metadata == ("accelerated_simulation", 60)
    natural_flag_count = flagged_count - injected_flagged_count
    assert natural_flag_count >= 0
    assert 40 <= elapsed_seconds < 75
    assert not (tmp_path / "live.db").exists()
    print(
        "60x integration: "
        f"elapsed={elapsed_seconds:.2f}s, "
        f"bucket={target_count}, "
        f"target_flags={flagged_count} "
        f"(injected={injected_flagged_count}, natural={natural_flag_count}), "
        f"readiness={readiness_state}, baseline={baseline_count}"
    )


def test_60x_injection_flows_through_official_bucket_and_api(tmp_path) -> None:
    config, simulation_database = _simulation_config(tmp_path)
    initialize_simulation_database(simulation_database, 60)
    target_day = SIMULATION_START.astimezone(IST).date()
    previous_dates = []
    current_day = target_day - timedelta(days=1)
    while len(previous_dates) < 7:
        if current_day.weekday() < 5:
            previous_dates.append(current_day)
        current_day -= timedelta(days=1)

    for day in previous_dates:
        record_market_calendar_day(
            simulation_database,
            day,
            is_trading_day=True,
            source="accelerated-integration-test",
        )
    with sqlite3.connect(simulation_database) as connection:
        for day in previous_dates:
            local_start = datetime.combine(
                day, datetime_time(10, 30), tzinfo=IST
            )
            bucket_start = local_start.astimezone(timezone.utc)
            connection.execute(
                """
                INSERT INTO telemetry_buckets_15m (
                    data_origin, bucket_start_utc, bucket_end_utc, trading_date,
                    session_phase, slot_start_local, sample_count,
                    unique_second_count, expected_sample_count, coverage_pct,
                    invalid_count, duplicate_second_count, injected_sample_count,
                    cpu_mean_pct, cpu_median_pct, cpu_max_pct, cpu_mad_pct,
                    ram_mean_pct, throughput_mean_tps, is_complete,
                    is_contaminated, is_trading_day, confirmed_anomalous,
                    aggregated_at_utc
                ) VALUES (
                    'accelerated_simulation', ?, ?, ?, 'active_trading',
                    '10:30', 900, 900, 900, 100, 0, 0, 0, 50, 50, 50, 0,
                    60, 1000, 1, 0, 1, 0, ?
                )
                """,
                (
                    bucket_start.isoformat(),
                    (bucket_start + timedelta(minutes=15)).isoformat(),
                    day.isoformat(),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    start_demo_injection(
        simulation_database, duration_seconds=900, cpu_deviation_pct=30
    )
    clock = SimulationClock(60, 1, initial_time=SIMULATION_START)
    stop_event = threading.Event()
    worker_errors: list[BaseException] = []

    def execute_worker() -> None:
        try:
            run_worker(
                config,
                simulation_database,
                stop_event=stop_event,
                simulation_clock=clock,
            )
        except BaseException as error:
            worker_errors.append(error)

    worker_thread = threading.Thread(target=execute_worker, daemon=True)
    worker_thread.start()
    bucket_end = SIMULATION_START + timedelta(minutes=15)
    decision = None
    try:
        deadline = time.perf_counter() + 35
        while time.perf_counter() < deadline:
            with sqlite3.connect(simulation_database, timeout=1) as connection:
                decision = connection.execute(
                    """
                    SELECT decision.status, decision.score,
                           decision.scoring_version,
                           baseline.readiness_state,
                           baseline.selected_bucket_count,
                           bucket.is_contaminated
                    FROM official_bucket_decisions_15m AS decision
                    JOIN cpu_bucket_baselines_15m AS baseline
                      ON baseline.data_origin = decision.data_origin
                     AND baseline.target_bucket_start_utc =
                         decision.bucket_start_utc
                    JOIN telemetry_buckets_15m AS bucket
                      ON bucket.data_origin = decision.data_origin
                     AND bucket.bucket_start_utc = decision.bucket_start_utc
                    WHERE decision.data_origin = 'accelerated_simulation'
                      AND decision.bucket_end_utc = ?
                    """,
                    (bucket_end.isoformat(),),
                ).fetchone()
            if decision is not None:
                break
            time.sleep(0.1)
    finally:
        stop_event.set()
        worker_thread.join(timeout=5)

    injection = poll_demo_injection(simulation_database)
    with sqlite3.connect(simulation_database) as connection:
        injection_state = connection.execute(
            """
            SELECT status, samples_injected, first_sample_utc, last_sample_utc
            FROM demo_injection_state WHERE singleton_id = 1
            """
        ).fetchone()
    assert not worker_thread.is_alive()
    assert not worker_errors
    assert decision is not None
    assert decision[0] == "ANOMALOUS"
    assert decision[1] >= 6.0
    assert decision[2].startswith("cpu-median-mad-v1")
    assert decision[3:5] == ("BASELINE_READY", 7)
    assert decision[5] == 1
    assert injection is None
    assert injection_state[0] == "completed"
    assert injection_state[1] == 900
    assert injection_state[2] == SIMULATION_START.isoformat()
    assert injection_state[3] == (bucket_end - timedelta(seconds=1)).isoformat()
    with TestClient(create_app(simulation_database)) as client:
        response = client.get(
            "/api/telemetry/15m",
            params={
                "trading_date": target_day.isoformat(),
                "session": "active_trading",
                "status": "ANOMALOUS",
            },
        )
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["data_origin"] == "accelerated_simulation"
    assert items[0]["status"] == "ANOMALOUS"
    assert items[0]["target_contaminated"] is True
