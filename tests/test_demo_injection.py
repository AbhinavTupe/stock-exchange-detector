from datetime import datetime, timedelta, timezone
import json
import random
import sqlite3

import pytest
from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.config import WorkerConfig, parse_market_sessions
from telemetry.detector import build_reference_baselines
from telemetry.storage import (
    get_demo_injection_status,
    get_metric_demo_injection_status,
    initialize_database,
    poll_demo_injection,
    poll_metric_demo_injection,
    record_metric_demo_injected_sample,
    seed_detector_state,
    start_demo_injection,
    start_metric_demo_injection,
    stop_demo_injection,
)


def _client(database_path, *, client=("127.0.0.1", 50000)) -> TestClient:
    app = create_app(database_path)

    @app.middleware("http")
    async def set_test_client_address(request, call_next):
        request.scope["client"] = client
        return await call_next(request)

    return TestClient(
        app,
        base_url="http://127.0.0.1",
    )


def test_local_api_starts_stops_and_prevents_overlapping_injections(tmp_path) -> None:
    database_path = tmp_path / "injection.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        initial = client.get("/api/demo/injection")
        started = client.post(
            "/api/demo/injection",
            json={"duration_seconds": 10, "cpu_deviation_pct": 20},
        )
        overlapping = client.post("/api/demo/injection", json={})
        stopped = client.delete("/api/demo/injection")

    assert initial.status_code == 200
    assert initial.json()["status"] == "idle"
    assert started.status_code == 202
    assert started.json()["status"] == "pending"
    assert started.json()["duration_seconds"] == 10
    assert started.json()["cpu_deviation_pct"] == 20
    assert overlapping.status_code == 409
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "stopped"


def test_injection_duration_and_deviation_bounds_are_validated(tmp_path) -> None:
    database_path = tmp_path / "bounds.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        invalid_payloads = (
            {"duration_seconds": 4, "cpu_deviation_pct": 10},
            {"duration_seconds": 901, "cpu_deviation_pct": 10},
            {"duration_seconds": 10, "cpu_deviation_pct": 4},
            {"duration_seconds": 10, "cpu_deviation_pct": 31},
            {"duration_seconds": 10, "cpu_deviation_pct": "NaN"},
        )
        responses = [
            client.post("/api/demo/injection", json=payload)
            for payload in invalid_payloads
        ]

    assert all(response.status_code == 422 for response in responses)


def test_control_endpoints_reject_remote_and_cross_origin_requests(tmp_path) -> None:
    database_path = tmp_path / "access.db"
    initialize_database(database_path)

    with _client(database_path, client=("203.0.113.8", 51000)) as remote_client:
        remote_status = remote_client.get("/api/demo/injection")
        remote_start = remote_client.post("/api/demo/injection", json={})

    with _client(database_path) as local_client:
        cross_origin = local_client.post(
            "/api/demo/injection",
            json={},
            headers={"Origin": "http://example.test"},
        )

    assert remote_status.status_code == 403
    assert remote_start.status_code == 403
    assert cross_origin.status_code == 403
    assert get_demo_injection_status(database_path) is None


def test_injection_control_requires_worker_initialized_schema(tmp_path) -> None:
    database_path = tmp_path / "not-initialized.db"

    with _client(database_path) as client:
        status = client.get("/api/demo/injection")
        response = client.post("/api/demo/injection", json={})

    assert status.status_code == 503
    assert response.status_code == 503
    assert "start or restart" in response.json()["detail"]
    assert not database_path.exists()


def test_injection_expires_automatically(tmp_path) -> None:
    database_path = tmp_path / "expiry.db"
    initialize_database(database_path)
    start_demo_injection(database_path, duration_seconds=5, cpu_deviation_pct=15)
    active = poll_demo_injection(database_path)
    assert active is not None
    assert active["status"] == "active"

    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE demo_injection_state
            SET expires_at_utc = ?
            WHERE singleton_id = 1
            """,
            ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),),
        )

    assert poll_demo_injection(database_path) is None
    state = get_demo_injection_status(database_path)
    assert state is not None
    assert state["status"] == "completed"


def test_metric_injection_api_validates_targets_and_preserves_schedule(tmp_path) -> None:
    database_path = tmp_path / "metric-injection-api.db"
    initialize_database(database_path)
    scheduled_start = datetime(2026, 11, 4, 4, 0, tzinfo=timezone.utc)

    with _client(database_path) as client:
        started = client.post(
            "/api/demo/metric-injection",
            json={
                "duration_seconds": 1800,
                "scheduled_start_utc": scheduled_start.isoformat(),
                "metric_targets": {
                    "cpu": {"direction": "HIGH", "target_value": 100},
                    "ram": {"direction": "LOW", "target_value": 0},
                    "tps": {"direction": "HIGH", "target_value": 10000},
                },
            },
        )
        status = client.get("/api/demo/metric-injection")
        legacy_overlap = client.post(
            "/api/demo/injection",
            json={"duration_seconds": 10, "cpu_deviation_pct": 20},
        )
        impossible = client.post(
            "/api/demo/metric-injection",
            json={
                "duration_seconds": 30,
                "metric_targets": {
                    "cpu": {"direction": "HIGH", "target_value": 100.1}
                },
            },
        )
        stopped = client.delete("/api/demo/metric-injection")

    assert started.status_code == 202
    assert started.json()["status"] == "pending"
    assert started.json()["scheduled_start_utc"] == scheduled_start.isoformat()
    assert started.json()["metric_targets"]["ram"] == {
        "direction": "LOW",
        "target_value": 0,
    }
    assert status.json()["metric_targets"]["tps"]["target_value"] == 10000
    assert legacy_overlap.status_code == 409
    assert impossible.status_code == 422
    assert "will not be clamped" in impossible.json()["detail"]
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "stopped"


def test_metric_injection_uses_simulated_start_and_duration(tmp_path) -> None:
    database_path = tmp_path / "metric-injection-clock.db"
    initialize_database(database_path)
    start_time = datetime(2026, 11, 4, 4, 0, tzinfo=timezone.utc)
    state = start_metric_demo_injection(
        database_path,
        duration_seconds=30,
        metric_targets={"ram": {"direction": "LOW", "target_value": 5}},
        scheduled_start_utc=start_time,
    )

    assert poll_metric_demo_injection(
        database_path, start_time - timedelta(seconds=1)
    ) is None
    active = poll_metric_demo_injection(database_path, start_time)
    assert active is not None
    assert active["status"] == "active"
    record_metric_demo_injected_sample(
        database_path, state["injection_id"], start_time.isoformat(), 1
    )
    still_active = poll_metric_demo_injection(
        database_path, start_time + timedelta(seconds=29)
    )
    assert still_active is not None
    assert still_active["actual_duration_seconds"] == 1
    assert poll_metric_demo_injection(
        database_path, start_time + timedelta(seconds=30)
    ) is None
    completed = get_metric_demo_injection_status(database_path)
    assert completed is not None
    assert completed["status"] == "completed"


def test_runtime_injection_uses_worker_detector_and_recovers(tmp_path, monkeypatch, capsys) -> None:
    from telemetry import worker

    database_path = tmp_path / "worker-injection.db"
    sessions = parse_market_sessions("09:15-15:30")
    initialize_database(database_path)
    reference = build_reference_baselines(sessions)
    seed_detector_state(database_path, reference)
    with sqlite3.connect(database_path) as connection:
        starting_baseline = connection.execute(
            """
            SELECT cpu_history_json FROM detector_state
            WHERE context_key = 'weekday_market_midday'
            """
        ).fetchone()[0]

    control_client = _client(database_path)
    sleep_calls = 0
    original_random = random.Random
    seeded_random = original_random(0)

    class FixedClock(datetime):
        samples_created = 0

        @classmethod
        def now(cls, tz=None):
            cls.samples_created += 1
            timestamp = datetime(2026, 10, 28, 6, 0, tzinfo=timezone.utc)
            return timestamp + timedelta(seconds=cls.samples_created)

    class FixedSimulationClock(worker.SimulationClock):
        def __init__(self) -> None:
            super().__init__(
                1,
                0.001,
                initial_time=datetime(2026, 10, 28, 6, 0, tzinfo=timezone.utc),
            )
            self.timestamp = datetime(2026, 10, 28, 6, 0, tzinfo=timezone.utc)

        def now(self) -> datetime:
            return self.timestamp

        def sample_timestamp(self) -> datetime:
            timestamp = self.timestamp
            self.timestamp += timedelta(seconds=1)
            return timestamp

    def control_worker(seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 1:
            response = control_client.post(
                "/api/demo/injection",
                json={"duration_seconds": 30, "cpu_deviation_pct": 30},
            )
            assert response.status_code == 202
        elif sleep_calls == 8:
            response = control_client.delete("/api/demo/injection")
            assert response.status_code == 200
        elif sleep_calls == 26:
            raise KeyboardInterrupt

    monkeypatch.setattr(worker.time, "sleep", control_worker)
    monkeypatch.setattr(
        worker.random,
        "Random",
        lambda seed=None: seeded_random
        if seed is None
        else original_random(seed),
    )
    monkeypatch.setattr(worker, "datetime", FixedClock)
    config = WorkerConfig(
        database_path=str(database_path),
        sample_interval_seconds=0.001,
        market_sessions=sessions,
    )
    worker.run_worker(
        config, database_path, simulation_clock=FixedSimulationClock()
    )
    control_client.close()

    with sqlite3.connect(database_path) as connection:
        injected_rows = connection.execute(
            """
            SELECT timestamp_utc, cpu_utilization_pct, workload_context_json
            FROM telemetry_samples
            WHERE json_extract(workload_context_json, '$.demo_injection_id') IS NOT NULL
            ORDER BY timestamp_utc
            """
        ).fetchall()
        normal_after = connection.execute(
            """
            SELECT COUNT(*) FROM telemetry_samples
            WHERE timestamp_utc > ?
              AND json_extract(workload_context_json, '$.demo_injection_id') IS NULL
            """,
            (injected_rows[-1][0],),
        ).fetchone()[0]
        alert_count, closed_alert_count = connection.execute(
            """
            SELECT COUNT(*),
                   SUM(CASE WHEN closed_at_utc IS NOT NULL THEN 1 ELSE 0 END)
            FROM anomaly_events
            """
        ).fetchone()
        observation_count = connection.execute(
            "SELECT COUNT(*) FROM anomaly_observations"
        ).fetchone()[0]
        final_baseline = connection.execute(
            """
            SELECT cpu_history_json FROM detector_state
            WHERE context_key = 'weekday_market_midday'
            """
        ).fetchone()[0]

    assert len(injected_rows) == 7
    assert all(
        json.loads(row[2])["anomaly_injected"] is True for row in injected_rows
    )
    assert all(row[1] > 30 for row in injected_rows)
    assert normal_after >= 3
    assert observation_count >= alert_count >= 1
    assert closed_alert_count == alert_count
    assert final_baseline == starting_baseline
    state = get_demo_injection_status(database_path)
    assert state is not None
    assert state["status"] == "stopped"
    assert state["samples_injected"] == 7
    output = capsys.readouterr().out
    assert '"demo_injection_id"' in output
    assert "Worker stopped after 26 samples." in output


def test_simultaneous_metric_injection_uses_normal_worker_persistence(
    tmp_path, monkeypatch, capsys
) -> None:
    from telemetry import worker

    database_path = tmp_path / "metric-worker-injection.db"
    sessions = parse_market_sessions("09:15-15:30")
    initialize_database(database_path)
    seed_detector_state(database_path, build_reference_baselines(sessions))
    control_client = _client(database_path)
    sleep_calls = 0

    def control_worker(seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 1:
            response = control_client.post(
                "/api/demo/metric-injection",
                json={
                    "duration_seconds": 1800,
                    "metric_targets": {
                        "cpu": {"direction": "HIGH", "target_value": 99.5},
                        "ram": {"direction": "LOW", "target_value": 1.5},
                        "tps": {"direction": "HIGH", "target_value": 9999},
                    },
                },
            )
            assert response.status_code == 202
        elif sleep_calls == 8:
            response = control_client.delete("/api/demo/metric-injection")
            assert response.status_code == 200
        elif sleep_calls == 14:
            raise KeyboardInterrupt

    monkeypatch.setattr(worker.time, "sleep", control_worker)
    config = WorkerConfig(
        database_path=str(database_path),
        sample_interval_seconds=0.001,
        market_sessions=sessions,
    )
    worker.run_worker(config, database_path)
    control_client.close()

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT cpu_utilization_pct, ram_utilization_pct,
                   transaction_throughput_tps, workload_context_json
            FROM telemetry_samples
            WHERE json_extract(workload_context_json, '$.demo_injection_id') IS NOT NULL
            ORDER BY timestamp_utc
            """
        ).fetchall()
    state = get_metric_demo_injection_status(database_path)

    assert len(rows) == 7
    for cpu, ram, tps, context_json in rows:
        context = json.loads(context_json)
        assert (cpu, ram, tps) == (99.5, 1.5, 9999)
        assert context["anomaly_injected"] is True
        effects = json.loads(context["demo_injection_metrics"])
        assert set(effects) == {"cpu", "ram", "tps"}
    assert state is not None
    assert state["status"] == "stopped"
    assert state["samples_injected"] == 7
    assert state["metric_sample_counts"] == {"cpu": 7, "ram": 7, "tps": 7}
    simulated_stop = (
        datetime.fromisoformat(state["stopped_at_utc"])
        - datetime.fromisoformat(state["last_sample_utc"])
    ).total_seconds()
    assert abs(simulated_stop - 0.001) < 0.0002
    assert "demo_injection_id" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("metric", "direction", "target"),
    [
        ("cpu", "HIGH", 100),
        ("cpu", "LOW", 0),
        ("ram", "HIGH", 100),
        ("ram", "LOW", 0),
        ("tps", "HIGH", 10000),
        ("tps", "LOW", 0),
    ],
)
def test_each_metric_direction_is_applied_independently_by_worker(
    tmp_path, monkeypatch, capsys, metric, direction, target
) -> None:
    from telemetry import worker

    database_path = tmp_path / f"{metric}-{direction.lower()}-injection.db"
    sessions = parse_market_sessions("09:15-15:30")
    initialize_database(database_path)
    seed_detector_state(database_path, build_reference_baselines(sessions))
    control_client = _client(database_path)
    sleep_calls = 0

    def control_worker(seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 1:
            response = control_client.post(
                "/api/demo/metric-injection",
                json={
                    "duration_seconds": 1800,
                    "metric_targets": {
                        metric: {"direction": direction, "target_value": target}
                    },
                },
            )
            assert response.status_code == 202
        elif sleep_calls == 6:
            response = control_client.delete("/api/demo/metric-injection")
            assert response.status_code == 200
        elif sleep_calls == 10:
            raise KeyboardInterrupt

    monkeypatch.setattr(worker.time, "sleep", control_worker)
    worker.run_worker(
        WorkerConfig(
            database_path=str(database_path),
            sample_interval_seconds=0.001,
            market_sessions=sessions,
        ),
        database_path,
    )
    control_client.close()

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT cpu_utilization_pct, ram_utilization_pct,
                   transaction_throughput_tps, workload_context_json
            FROM telemetry_samples
            WHERE json_extract(workload_context_json, '$.demo_injection_id') IS NOT NULL
            """
        ).fetchall()
    state = get_metric_demo_injection_status(database_path)
    index = {"cpu": 0, "ram": 1, "tps": 2}[metric]

    assert len(rows) == 5
    assert all(row[index] == target for row in rows)
    assert all(
        set(json.loads(json.loads(row[3])["demo_injection_metrics"])) == {metric}
        for row in rows
    )
    assert state is not None
    assert state["metric_sample_counts"] == {metric: 5}
    assert state["metric_targets"][metric]["direction"] == direction
    capsys.readouterr()
