import json
import sqlite3
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from telemetry.config import parse_market_sessions
from telemetry.detector import (
    CpuAnomalyDetector,
    build_reference_baselines,
)
from telemetry.generator import generate_sample
from telemetry.worker import process_sample
from telemetry.storage import (
    initialize_database,
    load_detector_runtime_state,
    load_detector_state,
    save_sample_and_detection,
    seed_detector_state,
)


SESSIONS = parse_market_sessions("09:15-11:30,12:30-15:30")
REFERENCE_END = datetime(2026, 11, 1, tzinfo=timezone.utc)


def build_detector() -> CpuAnomalyDetector:
    return CpuAnomalyDetector(
        build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    )


def sample_at(
    timestamp: datetime, cpu: float, *, injected: bool = False
):
    sample = generate_sample(
        timestamp,
        SESSIONS,
        anomaly=injected,
        anomaly_cpu_pct=cpu,
    )
    return replace(sample, cpu_utilization_pct=cpu)


def test_normal_observations_are_evaluated_relative_to_context() -> None:
    detector = build_detector()
    normal = sample_at(datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 50)

    result = detector.evaluate(normal)

    assert result.baseline_ready
    assert not result.is_anomaly
    assert result.expected_cpu_pct is not None
    assert result.dynamic_threshold_pct is not None
    assert result.anomaly_score is not None
    assert result.severity == "normal"


def test_abnormal_cpu_spike_is_flagged_with_adaptive_explanation() -> None:
    detector = build_detector()
    spike = sample_at(datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 99)

    result = detector.evaluate(spike)

    assert result.is_anomaly
    assert result.expected_cpu_pct is not None
    assert result.expected_cpu_pct < spike.cpu_utilization_pct
    assert result.dynamic_threshold_pct is not None
    assert result.anomaly_score is not None
    assert result.severity in {"high", "critical"}
    assert "adaptive MAD threshold" in result.explanation


def test_expected_cpu_differs_by_weekday_weekend_and_market_context() -> None:
    detector = build_detector()
    weekend = detector.evaluate(
        sample_at(datetime(2026, 10, 31, 4, 30, tzinfo=timezone.utc), 12)
    )
    off_session = detector.evaluate(
        sample_at(datetime(2026, 10, 27, 1, 0, tzinfo=timezone.utc), 22)
    )
    market_session = detector.evaluate(
        sample_at(datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 50)
    )

    assert weekend.expected_cpu_pct is not None
    assert off_session.expected_cpu_pct is not None
    assert market_session.expected_cpu_pct is not None
    assert (
        weekend.expected_cpu_pct
        < off_session.expected_cpu_pct
        < market_session.expected_cpu_pct
    )


def test_flagged_injected_spike_is_not_added_to_normal_baseline(tmp_path) -> None:
    database_path = tmp_path / "telemetry.db"
    initial_baselines = build_reference_baselines(
        SESSIONS, end_time=REFERENCE_END
    )
    initialize_database(database_path)
    seed_detector_state(database_path, initial_baselines)
    detector = CpuAnomalyDetector(load_detector_state(database_path))
    profile = "weekday_market_midday"
    initial_history = detector.export_state()[profile]
    for offset in range(60):
        normal = sample_at(
            datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
            + timedelta(seconds=offset),
            50,
        )
        process_sample(database_path, detector, normal)
    state_before_incident = detector.export_state()[profile]
    incident = sample_at(
        datetime(2026, 10, 27, 4, 31, tzinfo=timezone.utc),
        95,
        injected=True,
    )
    result = process_sample(database_path, detector, incident)

    assert state_before_incident != initial_history
    assert incident.workload_context["anomaly_injected"] is True
    assert result.is_anomaly
    assert detector.export_state()[profile] == state_before_incident


def test_flagged_non_injected_observation_is_not_added_to_normal_baseline(
    tmp_path,
) -> None:
    database_path = tmp_path / "flagged.db"
    initialize_database(database_path)
    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    seed_detector_state(database_path, baselines)
    detector = CpuAnomalyDetector(load_detector_state(database_path))
    sample = sample_at(
        datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 99
    )
    before_baseline = detector.export_state()["weekday_market_midday"]
    before_quarantine = detector.export_baseline_quarantine()[
        "weekday_market_midday"
    ]

    result = process_sample(database_path, detector, sample)

    assert result.is_anomaly
    assert detector.export_state()["weekday_market_midday"] == before_baseline
    assert (
        detector.export_baseline_quarantine()["weekday_market_midday"]
        == before_quarantine
    )


def test_sustained_subthreshold_cpu_rise_is_detected_before_baseline_contamination() -> None:
    detector = build_detector()
    profile = "weekday_market_midday"
    initial_history = detector.export_state()[profile]
    initial_median = sorted(initial_history)[len(initial_history) // 2]
    incident_cpu = initial_median + 15
    for index in range(12):
        baseline_sample = sample_at(
            datetime(2026, 10, 27, 4, 29, 30, tzinfo=timezone.utc)
            + timedelta(seconds=index),
            initial_median,
        )
        baseline_result = detector.evaluate(baseline_sample)
        detector.update_baseline(baseline_sample, baseline_result)
    flags = []

    for index in range(120):
        sample = sample_at(
            datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
            + timedelta(seconds=index),
            incident_cpu,
        )
        result = detector.evaluate(sample)
        flags.append(result.is_anomaly)
        if not result.is_anomaly:
            detector.update_baseline(sample, result)

    final_median = sorted(detector.export_state()[profile])[
        len(detector.export_state()[profile]) // 2
    ]
    first_detection = flags.index(True)
    assert 5 <= first_detection <= 11
    assert all(flags[first_detection:])
    assert final_median < initial_median + 1


def test_isolated_cpu_spike_does_not_pollute_history_or_linger() -> None:
    detector = build_detector()
    start = datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
    for index in range(12):
        baseline = sample_at(start + timedelta(seconds=index), 50)
        result = detector.evaluate(baseline)
        detector.update_baseline(baseline, result)

    profile = "weekday_market_midday"
    trusted_before_spike = detector.export_residual_history()[profile]
    spike = sample_at(start + timedelta(seconds=12), 99, injected=True)
    spike_result = detector.evaluate(spike)

    assert spike_result.is_anomaly
    assert detector.export_residual_history()[profile] == trusted_before_spike
    assert max(detector.export_suspect_residual_history()[profile]) <= (
        spike_result.dynamic_threshold_pct * 0.60 + 0.01
    )

    for index in range(13, 30):
        normal = sample_at(start + timedelta(seconds=index), 50)
        result = detector.evaluate(normal)
        assert not result.is_anomaly
        detector.update_baseline(normal, result)


def test_stale_residual_and_quarantine_history_is_discarded() -> None:
    start = datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
    detector = CpuAnomalyDetector(
        build_reference_baselines(SESSIONS, end_time=REFERENCE_END),
        residual_history={"weekday_market_midday": [20.0] * 12},
        baseline_quarantine={"weekday_market_midday": [90.0] * 20},
        last_evaluation_timestamps={
            "weekday_market_midday": start.isoformat()
        },
        suspect_residual_history={"weekday_market_midday": [20.0] * 12},
    )

    sample = sample_at(start + timedelta(seconds=61), 50)
    result = detector.evaluate(sample)

    assert not result.is_anomaly
    assert detector.export_residual_history()["weekday_market_midday"] == []
    assert abs(
        detector.export_suspect_residual_history()["weekday_market_midday"][0]
        + 0.465
    ) < 0.001
    assert (
        detector.export_baseline_quarantine().get("weekday_market_midday", [])
        == []
    )


def test_active_grouped_alert_survives_restart_and_closes(tmp_path) -> None:
    database_path = tmp_path / "restart-alert.db"
    initialize_database(database_path)
    seed_detector_state(
        database_path, build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    )
    initial_detector = CpuAnomalyDetector(load_detector_state(database_path))
    start = datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)

    for index in range(5):
        process_sample(
            database_path,
            initial_detector,
            sample_at(start + timedelta(seconds=index), 99),
        )

    (
        baseline,
        residual,
        configuration,
        quarantine,
        last_evaluations,
        suspect,
    ) = load_detector_runtime_state(database_path)
    restarted_detector = CpuAnomalyDetector(
        baseline,
        residual_history=residual,
        configuration=configuration,
        baseline_quarantine=quarantine,
        last_evaluation_timestamps=last_evaluations,
        suspect_residual_history=suspect,
    )
    for index in range(5, 10):
        process_sample(
            database_path,
            restarted_detector,
            sample_at(start + timedelta(seconds=index), 99),
        )
    for index in range(10, 13):
        process_sample(
            database_path,
            restarted_detector,
            sample_at(start + timedelta(seconds=index), 50),
        )

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT sample_count, closed_at_utc
            FROM anomaly_events ORDER BY timestamp_utc
            """
        ).fetchall()
        observation_count = connection.execute(
            "SELECT COUNT(*) FROM anomaly_observations"
        ).fetchone()[0]

    assert len(rows) == 1
    assert rows[0] == (10, (start + timedelta(seconds=12)).isoformat())
    assert observation_count == 10


def test_injected_normal_value_is_excluded_without_affecting_detection(tmp_path) -> None:
    database_path = tmp_path / "telemetry.db"
    initialize_database(database_path)
    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    seed_detector_state(database_path, baselines)
    detector = CpuAnomalyDetector(load_detector_state(database_path))
    sample = sample_at(
        datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 50, injected=True
    )

    result = process_sample(database_path, detector, sample)

    assert not result.is_anomaly
    assert detector.export_state()["weekday_market_midday"] == baselines[
        "weekday_market_midday"
    ]


def test_ram_and_throughput_do_not_independently_trigger_cpu_anomaly() -> None:
    detector = build_detector()
    timestamp = datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
    baseline_sample = sample_at(timestamp, 50)
    high_context = replace(
        baseline_sample,
        ram_utilization_pct=100,
        transaction_throughput_tps=0,
    )
    low_context = replace(
        baseline_sample,
        ram_utilization_pct=0,
        transaction_throughput_tps=5000,
    )

    assert detector.evaluate(high_context) == detector.evaluate(low_context)


def test_injection_ground_truth_flag_does_not_change_scoring() -> None:
    timestamp = datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
    ordinary_detector = build_detector()
    flagged_detector = build_detector()
    ordinary = sample_at(timestamp, 95)
    flagged = sample_at(timestamp, 95, injected=True)

    ordinary_result = ordinary_detector.evaluate(ordinary)
    flagged_result = flagged_detector.evaluate(flagged)

    assert ordinary_result == flagged_result


def test_same_cpu_value_is_assessed_against_each_context_baseline() -> None:
    detector = build_detector()
    timestamp = datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
    market_sample = sample_at(timestamp, 50)
    weekend_sample = replace(
        market_sample,
        workload_context={
            **market_sample.workload_context,
            "workload_profile": "weekend",
        },
    )

    market_result = detector.evaluate(market_sample)
    weekend_result = detector.evaluate(weekend_sample)

    assert not market_result.is_anomaly
    assert weekend_result.is_anomaly


def test_restart_restores_baseline_residual_history_and_configuration(tmp_path) -> None:
    first_database = tmp_path / "first.db"
    restarted_database = tmp_path / "restarted.db"
    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    for database in (first_database, restarted_database):
        initialize_database(database)
        seed_detector_state(database, baselines)
    custom_configuration = {
        "minimum_samples": 100,
        "window_size": 512,
        "mad_threshold_multiplier": 1.75,
        "minimum_threshold_pct": 2.0,
        "score_scale_multiplier": 1.4826,
    }
    uninterrupted = CpuAnomalyDetector(
        load_detector_state(first_database), configuration=custom_configuration
    )
    restarted = CpuAnomalyDetector(
        load_detector_state(restarted_database), configuration=custom_configuration
    )

    for index, cpu in enumerate((48.0, 52.0, 51.0, 49.0)):
        sample = sample_at(
            datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
            + timedelta(seconds=index),
            cpu,
        )
        for database, detector in (
            (first_database, uninterrupted),
            (restarted_database, restarted),
        ):
            process_sample(database, detector, sample)

    (
        restored_baseline,
        restored_residuals,
        restored_configuration,
        restored_quarantine,
        restored_timestamps,
        restored_suspect_history,
    ) = load_detector_runtime_state(restarted_database)
    resumed = CpuAnomalyDetector(
        restored_baseline,
        residual_history=restored_residuals,
        configuration=restored_configuration,
        baseline_quarantine=restored_quarantine,
        last_evaluation_timestamps=restored_timestamps,
        suspect_residual_history=restored_suspect_history,
    )
    assert resumed.export_state() == uninterrupted.export_state()
    assert resumed.export_residual_history() == uninterrupted.export_residual_history()
    assert (
        resumed.export_suspect_residual_history()
        == uninterrupted.export_suspect_residual_history()
    )
    assert (
        resumed.export_baseline_quarantine()
        == uninterrupted.export_baseline_quarantine()
    )
    assert resumed.export_configuration() == uninterrupted.export_configuration()
    assert resumed.export_residual_history()["weekday_market_midday"]
    assert resumed.export_configuration()["mad_threshold_multiplier"] == 1.75

    next_sample = sample_at(
        datetime(2026, 10, 27, 4, 31, tzinfo=timezone.utc), 95
    )
    expected_result = uninterrupted.evaluate(next_sample)
    resumed_result = resumed.evaluate(next_sample)

    assert resumed_result.expected_cpu_pct == expected_result.expected_cpu_pct
    assert resumed_result.residual_pct == expected_result.residual_pct
    assert (
        resumed_result.dynamic_threshold_pct
        == expected_result.dynamic_threshold_pct
    )
    assert resumed_result.anomaly_score == expected_result.anomaly_score
    assert resumed_result.is_anomaly == expected_result.is_anomaly


def test_warmup_does_not_emit_anomaly_or_expected_cpu() -> None:
    detector = CpuAnomalyDetector({})
    result = detector.evaluate(
        sample_at(datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 99)
    )

    assert not result.baseline_ready
    assert not result.is_anomaly
    assert result.expected_cpu_pct is None
    assert result.severity == "warmup"


def test_anomaly_event_and_clean_baseline_state_persist(tmp_path) -> None:
    database_path = tmp_path / "telemetry.db"
    initialize_database(database_path)
    seed_detector_state(database_path, build_reference_baselines(SESSIONS, end_time=REFERENCE_END))
    detector = CpuAnomalyDetector(load_detector_state(database_path))
    spike = sample_at(datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 99)
    result = detector.evaluate(spike)

    save_sample_and_detection(database_path, spike, result, detector)

    with sqlite3.connect(database_path) as connection:
        event = connection.execute(
            """
            SELECT timestamp_utc, host_label, source_label, actual_cpu_pct,
                   expected_cpu_pct, dynamic_threshold_pct, anomaly_score,
                   severity, explanation
            FROM anomaly_events
            """
        ).fetchone()
    persisted_state = load_detector_state(database_path)

    assert event is not None
    assert event[0] == spike.timestamp.isoformat()
    assert event[1] == "NSE_SIM-synthetic-host"
    assert event[2] == "NSE_SIM"
    assert event[3] == 99
    assert event[4] == result.expected_cpu_pct
    assert event[5] == result.dynamic_threshold_pct
    assert event[6] == result.anomaly_score
    assert event[7] == result.severity
    assert "adaptive MAD threshold" in event[8]
    assert 99 not in persisted_state["weekday_market_midday"]


def test_sustained_anomaly_is_grouped_but_each_sample_remains_recorded(
    tmp_path,
) -> None:
    database_path = tmp_path / "alerts.db"
    initialize_database(database_path)
    seed_detector_state(
        database_path, build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    )
    detector = CpuAnomalyDetector(load_detector_state(database_path))
    start = datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)

    for index in range(20):
        process_sample(
            database_path,
            detector,
            sample_at(start + timedelta(seconds=index), 99),
        )

    with sqlite3.connect(database_path) as connection:
        alert_before_recovery = connection.execute(
            """
            SELECT COUNT(*), MAX(sample_count), MAX(closed_at_utc)
            FROM anomaly_events
            """
        ).fetchone()
        observations_during_incident = connection.execute(
            "SELECT COUNT(*) FROM anomaly_observations"
        ).fetchone()[0]

    assert alert_before_recovery == (1, 20, None)
    assert observations_during_incident == 20

    for index in range(3):
        process_sample(
            database_path,
            detector,
            sample_at(start + timedelta(seconds=20 + index), 50),
        )
    process_sample(
        database_path,
        detector,
        sample_at(start + timedelta(seconds=23), 99),
    )

    with sqlite3.connect(database_path) as connection:
        alerts = connection.execute(
            """
            SELECT sample_count, closed_at_utc
            FROM anomaly_events ORDER BY timestamp_utc
            """
        ).fetchall()
        observation_count = connection.execute(
            "SELECT COUNT(*) FROM anomaly_observations"
        ).fetchone()[0]

    assert len(alerts) == 2
    assert alerts[0][0] == 20
    assert alerts[0][1] == (start + timedelta(seconds=22)).isoformat()
    assert alerts[1][0] == 1
    assert alerts[1][1] is None
    assert observation_count == 21


def test_worker_continuously_generates_evaluates_and_persists(
    tmp_path, monkeypatch, capsys
) -> None:
    from telemetry import worker
    from telemetry.config import WorkerConfig

    database_path = tmp_path / "worker.db"
    config = WorkerConfig(
        database_path=str(database_path),
        sample_interval_seconds=1,
        market_sessions=SESSIONS,
    )
    sleep_calls = 0

    def stop_after_three_samples(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(worker.time, "sleep", stop_after_three_samples)
    worker.run_worker(
        config,
        database_path,
        anomaly_start_sample=2,
        anomaly_duration_samples=1,
    )
    output = capsys.readouterr().out

    with sqlite3.connect(database_path) as connection:
        sample_count = connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone()[0]
        calendar_count = connection.execute(
            "SELECT COUNT(*) FROM market_calendar_dates"
        ).fetchone()[0]
        special_session = connection.execute(
            """
            SELECT is_trading_day, calendar_source
            FROM market_calendar_dates WHERE local_date = '2026-11-08'
            """
        ).fetchone()
        event_count = connection.execute(
            "SELECT COUNT(*) FROM anomaly_events"
        ).fetchone()[0]
        injected_record = connection.execute(
            """
            SELECT workload_context_json FROM telemetry_samples
            WHERE cpu_utilization_pct = 95
            """
        ).fetchone()

    assert sample_count == 3
    assert calendar_count == 365
    assert special_session is not None
    assert special_session[0] == 0
    assert "SPECIAL_SESSION_PENDING_TIMINGS" in special_session[1]
    assert event_count == 1
    assert injected_record is not None
    assert json.loads(injected_record[0])["anomaly_injected"] is True
    assert "cpu_detection" in output
    assert "Worker stopped after 3 samples." in output


def test_worker_persists_at_approximately_one_sample_per_second(
    tmp_path, monkeypatch, capsys
) -> None:
    from telemetry import worker
    from telemetry.config import WorkerConfig

    database_path = tmp_path / "paced-worker.db"
    config = WorkerConfig(
        database_path=str(database_path),
        sample_interval_seconds=1,
        market_sessions=SESSIONS,
    )
    real_sleep = time.sleep
    sleep_calls = 0

    def stop_after_three_samples(seconds: float) -> None:
        nonlocal sleep_calls
        real_sleep(seconds)
        sleep_calls += 1
        if sleep_calls == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(worker.time, "sleep", stop_after_three_samples)
    worker.run_worker(config, database_path)
    capsys.readouterr()

    with sqlite3.connect(database_path) as connection:
        timestamps = [
            row[0]
            for row in connection.execute(
                "SELECT timestamp_utc FROM telemetry_samples ORDER BY timestamp_utc"
            )
        ]

    assert len(timestamps) == 3
    elapsed = [
        (
            datetime.fromisoformat(later) - datetime.fromisoformat(earlier)
        ).total_seconds()
        for earlier, later in zip(timestamps, timestamps[1:])
    ]
    assert all(0.9 <= interval <= 1.1 for interval in elapsed)


def test_worker_retries_transient_database_write_without_reevaluating_sample(
    tmp_path, monkeypatch, caplog
) -> None:
    from telemetry import worker

    database_path = tmp_path / "retry-worker.db"
    initialize_database(database_path)
    detector = build_detector()
    sample = sample_at(datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 50)
    original_save = worker.save_sample_and_detection
    save_attempts = 0
    retry_delays = []
    real_evaluate = detector.evaluate
    evaluation_count = 0

    def fail_once(*args, **kwargs):
        nonlocal save_attempts
        save_attempts += 1
        if save_attempts == 1:
            raise sqlite3.OperationalError("database is locked")
        return original_save(*args, **kwargs)

    def count_evaluations(*args, **kwargs):
        nonlocal evaluation_count
        evaluation_count += 1
        return real_evaluate(*args, **kwargs)

    monkeypatch.setattr(worker, "save_sample_and_detection", fail_once)
    monkeypatch.setattr(worker.time, "sleep", retry_delays.append)
    monkeypatch.setattr(detector, "evaluate", count_evaluations)

    process_sample(database_path, detector, sample)

    with sqlite3.connect(database_path) as connection:
        sample_count = connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone()[0]

    assert save_attempts == 2
    assert evaluation_count == 1
    assert retry_delays == [0.25]
    assert sample_count == 1
    assert "retrying" in caplog.text


def test_duplicate_sample_is_idempotent_in_storage(tmp_path) -> None:
    database_path = tmp_path / "duplicate-sample.db"
    initialize_database(database_path)
    detector = build_detector()
    sample = sample_at(datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc), 50)
    detection = detector.evaluate(sample)
    detector.update_baseline(sample, detection)

    assert save_sample_and_detection(
        database_path, sample, detection, detector
    ) is True
    assert save_sample_and_detection(
        database_path, sample, detection, detector
    ) is False

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone()[0] == 1
