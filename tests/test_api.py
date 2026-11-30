import json
import sqlite3

from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.storage import initialize_database


def _insert_sample(
    database_path, timestamp: str, cpu: float = 51.25
) -> None:
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, 'NSE_SIM', ?, 64.5, 1200, ?)
            """,
            (
                timestamp,
                cpu,
                json.dumps(
                    {
                        "workload_profile": "weekday_market_session",
                        "market_state": "open",
                        "anomaly_injected": False,
                    }
                ),
            ),
        )


def _insert_event(database_path, timestamp: str) -> None:
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO anomaly_events (
                timestamp_utc, host_label, source_label, actual_cpu_pct,
                expected_cpu_pct, dynamic_threshold_pct, anomaly_score,
                severity, explanation, workload_context_key,
                last_timestamp_utc, sample_count, max_anomaly_score
            ) VALUES (?, 'NSE_SIM-synthetic-host', 'NSE_SIM', 91.0, 52.0,
                      18.0, 2.17, 'high', 'CPU residual exceeded threshold.',
                      'weekday_market_session', ?, 2, 2.17)
            """,
            (timestamp, timestamp),
        )


def _client(database_path) -> TestClient:
    return TestClient(create_app(database_path))


def test_reads_recent_telemetry_and_persisted_anomaly_events(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "1")
    database_path = tmp_path / "telemetry.db"
    initialize_database(database_path)
    _insert_sample(database_path, "2026-10-28T12:00:00+00:00", cpu=40.0)
    _insert_sample(database_path, "2026-10-28T12:00:01+00:00", cpu=51.25)
    _insert_event(database_path, "2026-10-28T12:00:01+00:00")

    with _client(database_path) as client:
        health = client.get("/api/health")
        telemetry = client.get("/api/telemetry", params={"limit": 1})
        events = client.get("/api/anomaly-events")

    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "database_available": True,
        "synthetic_label": "NSE_SIM",
        "mode": "REAL-TIME",
        "simulation_speed": 1,
    }
    assert telemetry.status_code == 200
    assert telemetry.json() == {
        "count": 1,
        "items": [
            {
                "timestamp_utc": "2026-10-28T12:00:01+00:00",
                "source_label": "NSE_SIM",
                "cpu_utilization_pct": 51.25,
                "ram_utilization_pct": 64.5,
                "transaction_throughput_tps": 1200,
                "workload_context": {
                    "workload_profile": "weekday_market_session",
                    "market_state": "open",
                    "anomaly_injected": False,
                },
            }
        ],
    }
    assert events.status_code == 200
    assert events.json() == {
        "count": 1,
        "items": [
            {
                "timestamp_utc": "2026-10-28T12:00:01+00:00",
                "last_timestamp_utc": "2026-10-28T12:00:01+00:00",
                "closed_at_utc": None,
                "status": "open",
                "host_label": "NSE_SIM-synthetic-host",
                "source_label": "NSE_SIM",
                "actual_cpu_pct": 91.0,
                "expected_cpu_pct": 52.0,
                "dynamic_threshold_pct": 18.0,
                "anomaly_score": 2.17,
                "severity": "high",
                "explanation": "CPU residual exceeded threshold.",
                "workload_context_key": "weekday_market_session",
                "sample_count": 2,
                "max_anomaly_score": 2.17,
            }
        ],
    }


def test_empty_tables_return_empty_results(tmp_path) -> None:
    database_path = tmp_path / "empty.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        telemetry = client.get("/api/telemetry")
        events = client.get("/api/anomaly-events")

    assert telemetry.status_code == 200
    assert telemetry.json() == {"count": 0, "items": []}
    assert events.status_code == 200
    assert events.json() == {"count": 0, "items": []}


def test_health_reports_accelerated_mode(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TELEMETRY_SIMULATION_SPEED", "60")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "live.db"))
    monkeypatch.setenv("SAMPLE_INTERVAL_SECONDS", "1")
    monkeypatch.setenv(
        "TELEMETRY_SIMULATION_DATABASE_PATH", str(tmp_path / "simulation.db")
    )
    database_path = tmp_path / "simulation.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        health = client.get("/api/health")

    assert health.status_code == 200
    assert health.json()["mode"] == "ACCELERATED SIMULATION"
    assert health.json()["simulation_speed"] == 60


def test_query_limits_are_validated(tmp_path) -> None:
    database_path = tmp_path / "limits.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        for endpoint in ("/api/telemetry", "/api/anomaly-events"):
            assert client.get(endpoint, params={"limit": 0}).status_code == 422
            assert client.get(endpoint, params={"limit": 501}).status_code == 422
            assert client.get(endpoint, params={"limit": "invalid"}).status_code == 422


def test_missing_database_is_reported_without_creating_it(tmp_path) -> None:
    database_path = tmp_path / "not-created.db"

    with _client(database_path) as client:
        health = client.get("/api/health")
        telemetry = client.get("/api/telemetry")
        events = client.get("/api/anomaly-events")

    assert health.status_code == 200
    assert health.json()["status"] == "degraded"
    assert health.json()["database_available"] is False
    assert telemetry.status_code == 503
    assert events.status_code == 503
    assert not database_path.exists()


def test_api_reads_do_not_mutate_persisted_records(tmp_path) -> None:
    database_path = tmp_path / "readonly.db"
    initialize_database(database_path)
    _insert_sample(database_path, "2026-10-28T12:00:00+00:00")
    _insert_event(database_path, "2026-10-28T12:00:00+00:00")

    table_names = (
        "telemetry_samples",
        "detector_state",
        "anomaly_events",
        "anomaly_observations",
        "anomaly_alert_state",
    )

    def snapshot() -> dict[str, list[tuple]]:
        with sqlite3.connect(database_path) as connection:
            return {
                table: connection.execute(f'SELECT * FROM "{table}"').fetchall()
                for table in table_names
            }

    before = snapshot()
    with _client(database_path) as client:
        client.get("/api/health")
        client.get("/api/telemetry")
        client.get("/api/anomaly-events")
    after = snapshot()

    assert after == before


def test_reads_legacy_event_schema_without_optional_fields(tmp_path) -> None:
    database_path = tmp_path / "legacy.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE telemetry_samples (
                timestamp_utc TEXT PRIMARY KEY,
                source_label TEXT NOT NULL,
                cpu_utilization_pct REAL NOT NULL,
                ram_utilization_pct REAL NOT NULL,
                transaction_throughput_tps INTEGER NOT NULL,
                workload_context_json TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE anomaly_events (
                timestamp_utc TEXT PRIMARY KEY,
                host_label TEXT NOT NULL,
                source_label TEXT NOT NULL,
                actual_cpu_pct REAL NOT NULL,
                expected_cpu_pct REAL NOT NULL,
                dynamic_threshold_pct REAL NOT NULL,
                anomaly_score REAL NOT NULL,
                severity TEXT NOT NULL,
                explanation TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO anomaly_events VALUES (
                '2026-10-28T12:00:00+00:00', 'NSE_SIM-synthetic-host',
                'NSE_SIM', 91, 52, 18, 2.17, 'high', 'Legacy event.'
            )
            """
        )

    with _client(database_path) as client:
        response = client.get("/api/anomaly-events")

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["timestamp_utc"] == "2026-10-28T12:00:00+00:00"
    assert item["last_timestamp_utc"] is None
    assert item["closed_at_utc"] is None
    assert item["status"] is None
    assert item["workload_context_key"] is None


def test_dashboard_and_local_assets_are_served_by_api(tmp_path) -> None:
    database_path = tmp_path / "dashboard.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        page = client.get("/dashboard/")
        script = client.get("/dashboard/dashboard.js")
        stylesheet = client.get("/dashboard/styles.css")

    assert page.status_code == 200
    assert "NSE_SIM" in page.text
    assert "SIMULATED DATA" in page.text
    assert "Start Injection" in page.text
    assert "injection-duration" in page.text
    assert "Historical mean utilization" in page.text
    assert "Phase 11.10 + Isolation Forest" in page.text
    assert 'option value="30">30 days</option>' in page.text
    assert script.status_code == 200
    assert "api/telemetry" in script.text
    assert "/api/demo/metric-injection/monitor" in script.text
    assert "/api/experimental/15m?" not in script.text
    assert "model_agreement" not in script.text
    assert "injection_id" in script.text
    assert "/api/history?days=" in script.text
    assert stylesheet.status_code == 200
    assert "metric-grid" in stylesheet.text
