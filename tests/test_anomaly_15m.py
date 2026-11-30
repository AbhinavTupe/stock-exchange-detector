import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from telemetry.anomaly_15m import (
    analyze_15m_window,
    process_completed_windows,
)
from telemetry.storage import initialize_database

INDIA = ZoneInfo("Asia/Kolkata")
OPEN_END = datetime(2026, 10, 26, 10, 0, tzinfo=INDIA).astimezone(timezone.utc)


def _insert_windows(
    database_path,
    target_end=OPEN_END,
    *,
    reference_session="opening",
    target_session="opening",
    reference_cpu=50.0,
    target_cpu=50.0,
    reference_count=1800,
    target_count=900,
    injected_reference=(),
    flagged_reference=(),
    flagged_target=(),
    target_overrides=None,
):
    reference_start = target_end - timedelta(minutes=45)
    target_start = target_end - timedelta(minutes=15)
    target_overrides = target_overrides or {}
    rows = []
    observations = []
    for window_start, count, base_cpu, session, injected_offsets, flagged_offsets in (
        (
            reference_start,
            reference_count,
            reference_cpu,
            reference_session,
            set(injected_reference),
            set(flagged_reference),
        ),
        (
            target_start,
            target_count,
            target_cpu,
            target_session,
            set(),
            set(flagged_target),
        ),
    ):
        for index in range(count):
            timestamp = window_start + timedelta(seconds=index)
            cpu = target_overrides.get(index, base_cpu) if window_start == target_start else base_cpu
            context = {
                "timezone": "Asia/Kolkata",
                "session_phase": session,
                "workload_profile": (
                    "weekend"
                    if session == "weekend"
                    else "weekday_off_session"
                    if session == "weekday_off_session"
                    else "weekday_market_session"
                ),
                "anomaly_injected": index in injected_offsets,
            }
            rows.append(
                (
                    timestamp.isoformat(),
                    "NSE_SIM",
                    cpu + ((index % 9) - 4) * 0.25,
                    60.0 + index % 5,
                    1000 + index % 11,
                    json.dumps(context),
                )
            )
            if index in flagged_offsets:
                observations.append(
                    (
                        timestamp.isoformat(),
                        "weekday_market_session",
                        cpu,
                        base_cpu,
                        cpu - base_cpu,
                        10.0,
                        2.0,
                        "high",
                        "controlled labelled anomaly",
                    )
                )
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
        connection.executemany(
            """
            INSERT INTO anomaly_observations (
                timestamp_utc, workload_context_key, actual_cpu_pct,
                expected_cpu_pct, residual_pct, dynamic_threshold_pct,
                anomaly_score, severity, explanation
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            observations,
        )


def test_normal_windows_are_session_aware_across_market_day_types(tmp_path) -> None:
    scenarios = (
        (
            datetime(2026, 10, 26, 10, 0, tzinfo=INDIA),
            "opening",
        ),
        (
            datetime(2026, 10, 26, 10, 45, tzinfo=INDIA),
            "midday",
        ),
        (
            datetime(2026, 10, 26, 15, 15, tzinfo=INDIA),
            "closing",
        ),
        (
            datetime(2026, 10, 26, 8, 15, tzinfo=INDIA),
            "weekday_off_session",
        ),
        (
            datetime(2026, 10, 31, 12, 45, tzinfo=INDIA),
            "weekend",
        ),
    )
    for index, (local_end, session) in enumerate(scenarios):
        database_path = tmp_path / f"normal-{index}.db"
        initialize_database(database_path)
        end = local_end.astimezone(timezone.utc)
        _insert_windows(
            database_path,
            end,
            reference_session=session,
            target_session=session,
        )

        result = analyze_15m_window(database_path, end)

        assert result.status == "NORMAL"
        assert result.session_label == session
        assert result.reference_sample_count == 1800
        assert result.target_sample_count == 900
        assert result.reference_coverage_pct == 100
        assert result.target_coverage_pct == 100


def test_half_open_windows_do_not_double_count_boundary_readings(tmp_path) -> None:
    database_path = tmp_path / "boundaries.db"
    initialize_database(database_path)
    _insert_windows(database_path)

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.target_start_utc == "2026-10-26T04:15:00+00:00"
    assert result.target_end_utc == "2026-10-26T04:30:00+00:00"
    assert result.reference_start_utc == "2026-10-26T03:45:00+00:00"
    assert result.reference_end_utc == result.target_start_utc
    assert result.reference_sample_count == 1800
    assert result.target_sample_count == 900


def test_fractional_reading_at_target_end_is_excluded(tmp_path) -> None:
    database_path = tmp_path / "fractional-boundary.db"
    initialize_database(database_path)
    _insert_windows(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_samples VALUES (
                ?, 'NSE_SIM', 99, 60, 1000, '{}'
            )
            """,
            (
                (OPEN_END + timedelta(microseconds=500000)).isoformat(),
            ),
        )

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.target_sample_count == 900
    assert result.target_cpu_max_pct < 99


def test_session_transition_is_not_compared_as_normal(tmp_path) -> None:
    database_path = tmp_path / "transition.db"
    initialize_database(database_path)
    transition_end = datetime(2026, 10, 26, 10, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    _insert_windows(
        database_path,
        transition_end,
        reference_session="opening",
        target_session="midday",
    )

    result = analyze_15m_window(database_path, transition_end)

    assert result.status == "SESSION_MIXED"
    assert "no cross-session comparison" in result.explanation


def test_context_session_must_match_timestamp_derived_market_session(tmp_path) -> None:
    database_path = tmp_path / "session-context-mismatch.db"
    initialize_database(database_path)
    _insert_windows(
        database_path,
        reference_session="midday",
        target_session="midday",
    )

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.status == "SESSION_MIXED"
    assert result.session_label == "inconsistent"


def test_sudden_spike_and_short_anomaly_hidden_by_averages_are_detected(
    tmp_path,
) -> None:
    database_path = tmp_path / "short-spike.db"
    initialize_database(database_path)
    _insert_windows(
        database_path,
        target_overrides={301: 99.0},
        flagged_target={301},
    )

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.status == "ANOMALOUS"
    assert result.anomaly_count == 1
    assert result.sustained_anomaly_duration_seconds == 1
    assert result.target_cpu_mean_pct - result.reference_cpu_mean_pct < 1
    assert "maximum CPU" in result.explanation


def test_sustained_cpu_shift_uses_robust_location_and_flag_duration(tmp_path) -> None:
    database_path = tmp_path / "sustained.db"
    initialize_database(database_path)
    _insert_windows(
        database_path,
        target_cpu=70.0,
        flagged_target=range(300, 360),
    )

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.status == "ANOMALOUS"
    assert result.cpu_deviation_pct >= 19
    assert result.cpu_deviation_score >= 2
    assert result.anomaly_count == 60
    assert result.sustained_anomaly_duration_seconds == 60


def test_reference_injections_and_flagged_samples_are_excluded_and_reported(
    tmp_path,
) -> None:
    database_path = tmp_path / "contaminated-reference.db"
    initialize_database(database_path)
    _insert_windows(
        database_path,
        injected_reference=range(30),
        flagged_reference=range(30, 60),
    )

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.status == "NORMAL"
    assert result.reference_contaminated is True
    assert result.reference_excluded_count == 60
    assert result.reference_usable_sample_count == 1740
    assert "Reference data was contaminated" in result.explanation


def test_insufficient_target_and_reference_are_distinguished(tmp_path) -> None:
    target_database = tmp_path / "incomplete-target.db"
    initialize_database(target_database)
    _insert_windows(target_database, target_count=800)
    target_result = analyze_15m_window(target_database, OPEN_END)
    assert target_result.status == "INSUFFICIENT_DATA"

    reference_database = tmp_path / "incomplete-reference.db"
    initialize_database(reference_database)
    _insert_windows(reference_database, reference_count=1500)
    reference_result = analyze_15m_window(reference_database, OPEN_END)
    assert reference_result.status == "INSUFFICIENT_REFERENCE"


def test_empty_reference_is_insufficient_not_a_session_transition(tmp_path) -> None:
    database_path = tmp_path / "empty-reference.db"
    initialize_database(database_path)
    _insert_windows(database_path, reference_count=0)

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.status == "INSUFFICIENT_REFERENCE"


def test_duplicate_seconds_reduce_coverage_and_are_counted(tmp_path) -> None:
    database_path = tmp_path / "duplicate-seconds.db"
    initialize_database(database_path)
    _insert_windows(database_path, target_count=899)
    duplicate_timestamp = OPEN_END - timedelta(minutes=15) + timedelta(
        seconds=10, microseconds=500000
    )
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_samples VALUES (
                ?, 'NSE_SIM', 50, 60, 1000, ?
            )
            """,
            (
                duplicate_timestamp.isoformat(),
                json.dumps(
                    {
                        "session_phase": "opening",
                        "workload_profile": "weekday_market_session",
                    }
                ),
            ),
        )

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.target_sample_count == 900
    assert result.target_duplicate_second_count == 1
    assert result.target_coverage_pct < 100


def test_invalid_target_timestamp_is_explicitly_insufficient(tmp_path) -> None:
    database_path = tmp_path / "invalid-timestamp.db"
    initialize_database(database_path)
    _insert_windows(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_samples VALUES (
                '2026-10-26T04:20:01+00:00broken',
                'NSE_SIM', 50, 60, 1000, '{}'
            )
            """
        )

    result = analyze_15m_window(database_path, OPEN_END)

    assert result.status == "INSUFFICIENT_DATA"
    assert result.target_invalid_count == 1


def test_completed_windows_are_idempotent_and_restart_recovers_missing_results(
    tmp_path,
) -> None:
    database_path = tmp_path / "restart.db"
    initialize_database(database_path)
    _insert_windows(database_path)
    completed_end = OPEN_END

    assert process_completed_windows(database_path, now=completed_end) > 0
    assert process_completed_windows(database_path, now=completed_end) == 0
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "DELETE FROM anomaly_analysis_15m WHERE target_end_utc = ?",
            (completed_end.isoformat(),),
        )
    assert process_completed_windows(database_path, now=completed_end) == 1


def test_future_incomplete_window_is_not_processed(tmp_path) -> None:
    database_path = tmp_path / "future-window.db"
    initialize_database(database_path)
    _insert_windows(database_path)
    not_completed = OPEN_END - timedelta(seconds=1)

    process_completed_windows(database_path, now=not_completed)
    with sqlite3.connect(database_path) as connection:
        incomplete = connection.execute(
            "SELECT 1 FROM anomaly_analysis_15m WHERE target_end_utc = ?",
            (OPEN_END.isoformat(),),
        ).fetchone()
    assert incomplete is None


def test_15m_scheduler_does_not_block_worker_startup(monkeypatch, tmp_path) -> None:
    from telemetry import worker

    database_path = tmp_path / "scheduler.db"
    initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, 'NSE_SIM', 50, 60, 1000, '{}')
            """,
            (datetime.now(timezone.utc).isoformat(),),
        )

    started = threading.Event()
    release = threading.Event()

    def blocked_analysis(*_args, **_kwargs):
        started.set()
        release.wait(timeout=2)
        return 0

    monkeypatch.setattr(
        worker, "process_completed_bucket_windows", blocked_analysis
    )
    start = time.perf_counter()
    stop_event, thread = worker.start_15m_analysis_scheduler(
        database_path, 0.9
    )
    startup_duration = time.perf_counter() - start

    try:
        assert startup_duration < 0.5
        assert started.wait(timeout=1)
    finally:
        stop_event.set()
        release.set()
        thread.join(timeout=1)
    assert not thread.is_alive()


@pytest.mark.parametrize("coverage", [0, -0.1, 1.01])
def test_invalid_coverage_threshold_is_rejected(tmp_path, coverage) -> None:
    database_path = tmp_path / "invalid-threshold.db"
    initialize_database(database_path)
    _insert_windows(database_path)
    with pytest.raises(ValueError, match="minimum_coverage"):
        analyze_15m_window(database_path, OPEN_END, minimum_coverage=coverage)
