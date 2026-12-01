from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
import sqlite3
import time

from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.experimental_shadow import shadow_database_path
from telemetry.phase11_18_live import initialize_live_store, live_database_path
from telemetry.storage import initialize_database, start_metric_demo_injection


INJECTION_ID = "phase11-21-cpu-injection"
SAMPLE_TIME = "2026-11-06T03:50:00+00:00"
BUCKET_START = "2026-11-06T03:45:00+00:00"
BUCKET_END = "2026-11-06T04:00:00+00:00"
PROCESSING_TIME = "2026-12-01T04:05:00+00:00"


def _insert_injection(database_path, *, timestamp: str = SAMPLE_TIME) -> None:
    start_metric_demo_injection(
        database_path,
        30,
        {"cpu": {"direction": "HIGH", "target_value": 100}},
    )
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE metric_demo_injections
            SET injection_id = ?, status = 'completed',
                started_at_utc = ?, stopped_at_utc = ?,
                actual_duration_seconds = 1, samples_injected = 1,
                metric_sample_counts_json = '{"cpu":1}',
                first_sample_utc = ?, last_sample_utc = ?
            """,
            (
                INJECTION_ID,
                timestamp,
                timestamp,
                timestamp,
                timestamp,
            ),
        )
        for offset, cpu, injection_id in (
            (0, 100.0, INJECTION_ID),
            (1, 53.0, None),
            (2, 51.0, None),
        ):
            sample_time = datetime.fromisoformat(timestamp).replace(
                second=offset
            ).isoformat()
            connection.execute(
                """
                INSERT INTO telemetry_samples (
                    timestamp_utc, source_label, cpu_utilization_pct,
                    ram_utilization_pct, transaction_throughput_tps,
                    workload_context_json
                ) VALUES (?, 'NSE_SIM', ?, 60, 1200, ?)
                """,
                (
                    sample_time,
                    cpu,
                    json.dumps(
                        {
                            "anomaly_injected": injection_id is not None,
                            "demo_injection_id": injection_id,
                            "data_origin": "accelerated_simulation",
                            "session_phase": "opening",
                        }
                    ),
                ),
            )


def _insert_phase18_decision(
    database_path,
    injection_id: str,
    status: str,
    *,
    evaluation_time: str | None = None,
) -> None:
    sidecar = initialize_live_store(database_path)
    if evaluation_time is None:
        evaluation_time = (
            "2026-11-06T03:50:15+00:00"
            if injection_id == INJECTION_ID
            else "2026-11-06T03:50:45+00:00"
        )
    window_end = datetime.fromisoformat(evaluation_time)
    window_start = (window_end - timedelta(seconds=59)).isoformat()
    with sqlite3.connect(sidecar) as connection:
        connection.execute(
            """
            INSERT INTO phase11_18_live_decisions (
                evaluation_timestamp_utc, metric, window_start_utc,
                window_end_utc, session_phase, slot_start_local, sample_count,
                readiness_state, status, direction, severity, score, threshold,
                detection_latency_seconds, injection_id, injection_start_utc,
                explanation
            ) VALUES (
                ?, 'cpu',
                ?, ?,
                'opening', '09:15', 60, 'BASELINE_READY', ?, 'HIGH', 'NONE',
                0.1, 4.0, NULL, ?, '2026-11-06T03:50:00+00:00', 'test fixture'
            )
            """,
            (
                evaluation_time,
                window_start,
                evaluation_time,
                status,
                injection_id,
            ),
        )


def _insert_complete_bucket(database_path) -> None:
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_buckets_15m (
                data_origin, bucket_start_utc, bucket_end_utc, trading_date,
                session_phase, slot_start_local, sample_count,
                unique_second_count, expected_sample_count, coverage_pct,
                invalid_count, duplicate_second_count, injected_sample_count,
                is_complete, is_contaminated, is_trading_day, aggregated_at_utc
            ) VALUES (
                'accelerated_simulation', ?, ?, '2026-11-06', 'opening',
                '09:45', 900, 900, 900, 100, 0, 0, 1, 1, 1, 1, ?
            )
            """,
            (BUCKET_START, BUCKET_END, BUCKET_END),
        )


def _insert_shadow_decisions(database_path, bucket_start: str) -> None:
    sidecar = shadow_database_path(database_path)
    with sqlite3.connect(sidecar) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS shadow_decisions (
                bucket_start_utc TEXT NOT NULL,
                data_origin TEXT NOT NULL,
                metric TEXT NOT NULL,
                experimental_status TEXT NOT NULL,
                score REAL,
                threshold REAL,
                readiness_state TEXT NOT NULL,
                detection_timestamp_utc TEXT,
                detection_delay_seconds REAL,
                isolation_forest_status TEXT NOT NULL,
                isolation_forest_score REAL,
                isolation_forest_direction TEXT,
                model_agreement TEXT
            )
            """
        )
        for metric in ("cpu", "ram", "tps"):
            connection.execute(
                """
                INSERT INTO shadow_decisions VALUES (
                    ?, 'accelerated_simulation', ?, 'NORMAL', 0.1, 4.0,
                    'BASELINE_READY', ?, NULL, 'HIGH_ANOMALY', -0.02, NULL, 'DISAGREE'
                )
                """,
                (bucket_start, metric, PROCESSING_TIME),
            )


def _monitor(database_path, *, injection_id: str | None = None) -> dict:
    with TestClient(create_app(database_path)) as client:
        response = client.get(
            "/api/demo/metric-injection/monitor",
            params={"injection_id": injection_id} if injection_id else None,
        )
    assert response.status_code == 200, response.text
    return response.json()


def test_monitor_filters_phase18_decisions_by_exact_injection_id(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    database_path = tmp_path / "monitor.db"
    initialize_database(database_path)
    _insert_injection(database_path)
    _insert_phase18_decision(database_path, "older-injection-id", "HIGH_ANOMALY")
    _insert_phase18_decision(
        database_path,
        INJECTION_ID,
        "HIGH_ANOMALY",
        evaluation_time="2026-11-06T03:50:15+00:00",
    )
    _insert_phase18_decision(
        database_path,
        INJECTION_ID,
        "NORMAL",
        evaluation_time="2026-11-06T03:50:30+00:00",
    )

    monitor = _monitor(database_path, injection_id=INJECTION_ID)

    assert monitor["injection_id"] == INJECTION_ID
    assert monitor["observed_injected_sample_count"] == 1
    assert monitor["phase11_18"]["metrics"]["cpu"]["status"] == "NO_ANOMALY_DETECTED"
    assert monitor["phase11_18"]["has_anomaly"] is True
    assert monitor["phase11_18"]["latest_status_by_metric"]["cpu"]["status"] == "NORMAL"
    decisions = monitor["phase11_18"]["decisions"]
    assert len(decisions) == 2
    assert all(decision["injection_id"] == INJECTION_ID for decision in decisions)
    assert [decision["status"] for decision in decisions] == [
        "HIGH_ANOMALY",
        "NORMAL",
    ]
    assert monitor["buckets"][0]["bucket_state"] == "WAITING_FOR_BUCKET"
    assert monitor["buckets"][0]["metrics"] == {}
    assert monitor["buckets"][0]["injected_sample_count"] == 1
    assert monitor["buckets"][0]["normal_sample_count"] == 2
    assert monitor["buckets"][0]["bucket_sample_count"] == 3


def test_monitor_exposes_bucket_decisions_only_after_exact_bucket_processing(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    database_path = tmp_path / "evaluated.db"
    initialize_database(database_path)
    _insert_injection(database_path)
    _insert_complete_bucket(database_path)
    _insert_shadow_decisions(database_path, "2026-11-06T03:30:00+00:00")
    _insert_shadow_decisions(database_path, BUCKET_START)

    monitor = _monitor(database_path, injection_id=INJECTION_ID)

    bucket = monitor["buckets"][0]
    assert bucket["bucket_state"] == "EVALUATED"
    assert bucket["bucket_start_utc"] == BUCKET_START
    assert bucket["injection_id"] == INJECTION_ID
    assert bucket["metrics"]["cpu"]["phase11_10"]["injection_id"] == INJECTION_ID
    assert bucket["metrics"]["cpu"]["isolation_forest"]["injection_id"] == INJECTION_ID
    assert bucket["metrics"]["cpu"]["phase11_10"]["window_start_utc"] == BUCKET_START
    assert bucket["metrics"]["cpu"]["phase11_10"]["result_timestamp_utc"] == BUCKET_END
    assert bucket["metrics"]["cpu"]["phase11_10"]["processing_timestamp_utc"] == PROCESSING_TIME
    assert bucket["combined_detectors"]["isolation_forest"] == {
        "model": "ISOLATION FOREST",
        "scope": "COMBINED_CPU_RAM_TPS",
        "status": "HIGH_ANOMALY",
        "score": -0.02,
        "result_timestamp_utc": BUCKET_END,
        "processing_timestamp_utc": PROCESSING_TIME,
        "window_start_utc": BUCKET_START,
        "window_end_utc": BUCKET_END,
        "injection_id": INJECTION_ID,
    }


def test_phase18_anomaly_summary_uses_all_exact_id_decisions(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    database_path = tmp_path / "long-phase18-history.db"
    initialize_database(database_path)
    _insert_injection(database_path)
    first_evaluation = datetime.fromisoformat("2026-11-06T03:50:15+00:00")
    for index in range(121):
        _insert_phase18_decision(
            database_path,
            INJECTION_ID,
            "HIGH_ANOMALY" if index == 0 else "NORMAL",
            evaluation_time=(
                first_evaluation + timedelta(seconds=index * 15)
            ).isoformat(),
        )

    monitor = _monitor(database_path, injection_id=INJECTION_ID)

    assert monitor["phase11_18"]["has_anomaly"] is True
    assert monitor["phase11_18"]["latest_status_by_metric"]["cpu"]["status"] == "NORMAL"
    assert len(monitor["phase11_18"]["decisions"]) == 120


def test_monitor_reports_missing_bucket_detector_results_without_normal_fallback(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    database_path = tmp_path / "missing-results.db"
    initialize_database(database_path)
    _insert_injection(database_path)
    _insert_complete_bucket(database_path)

    monitor = _monitor(database_path, injection_id=INJECTION_ID)

    assert monitor["buckets"][0]["bucket_state"] == "WAITING_FOR_PROCESSING"
    assert monitor["buckets"][0]["metrics"] == {}
    assert monitor["lifecycle"] != "EVALUATED"


def test_monitor_marks_unsupported_session_partial(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    database_path = tmp_path / "unsupported.db"
    initialize_database(database_path)
    _insert_injection(database_path, timestamp="2026-11-06T10:30:00+00:00")

    monitor = _monitor(database_path, injection_id=INJECTION_ID)

    assert monitor["lifecycle"] == "PARTIAL"
    assert monitor["buckets"][0]["bucket_state"] == "UNSUPPORTED_SESSION"
    assert monitor["phase11_18"]["status"] == "UNSUPPORTED_SESSION"


def test_monitor_reports_persisted_worker_failure(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    database_path = tmp_path / "worker-error.db"
    initialize_database(database_path)
    _insert_injection(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE metric_demo_injections SET status='failed', execution_error=?",
            ("worker exited during injection",),
        )

    monitor = _monitor(database_path, injection_id=INJECTION_ID)

    assert monitor["lifecycle"] == "ERROR"
    assert monitor["errors"] == ["worker exited during injection"]


def test_monitor_reports_stale_worker_when_bucket_results_are_pending(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    database_path = tmp_path / "stale-worker.db"
    initialize_database(database_path)
    _insert_injection(database_path)
    old_time = time.time() - 30
    os.utime(database_path, (old_time, old_time))

    monitor = _monitor(database_path, injection_id=INJECTION_ID)

    assert monitor["worker_status"] == "STALE"
    assert monitor["lifecycle"] == "ERROR"
    assert monitor["buckets"][0]["bucket_state"] == "WAITING_FOR_BUCKET"
