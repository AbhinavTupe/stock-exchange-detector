import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta

import psycopg
from psycopg import sql
import pytest
from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.phase11_18_live import live_database_path
from telemetry.postgres_copy import DEFAULT_SCHEMA, POSTGRES_DSN_ENV, copy_database
from telemetry.storage import initialize_database

READ_BACKEND_ENV = "TELEMETRY_READ_BACKEND"
POSTGRES_SCHEMA_ENV = "TELEMETRY_POSTGRES_SCHEMA"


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
        "write_mode": "sqlite",
        "degraded": False,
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


def test_default_backend_remains_sqlite_without_backend_environment(
    tmp_path, monkeypatch
) -> None:
    for name in (
        READ_BACKEND_ENV,
        POSTGRES_DSN_ENV,
        POSTGRES_SCHEMA_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    database_path = tmp_path / "default-backend.db"
    initialize_database(database_path)
    _insert_sample(database_path, "2026-10-28T12:00:00+00:00")

    with _client(database_path) as client:
        response = client.get("/api/telemetry")

    assert response.status_code == 200
    assert response.json()["items"][0]["timestamp_utc"] == (
        "2026-10-28T12:00:00+00:00"
    )


def test_postgres_backend_without_dsn_returns_clear_error_without_fallback(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv(READ_BACKEND_ENV, "postgres")
    monkeypatch.delenv(POSTGRES_DSN_ENV, raising=False)
    database_path = tmp_path / "no-fallback.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        response = client.get("/api/telemetry")

    assert response.status_code == 503
    assert response.json()["detail"] == (
        f"PostgreSQL read backend requires {POSTGRES_DSN_ENV}."
    )


def test_postgres_connection_errors_do_not_reach_api_response(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv(READ_BACKEND_ENV, "postgres")
    monkeypatch.setenv(POSTGRES_DSN_ENV, "unit-test-dsn-marker")

    def fail_connection(*args, **kwargs):
        raise psycopg.OperationalError("unit-test-dsn-marker")

    monkeypatch.setattr("telemetry.api.psycopg.connect", fail_connection)
    database_path = tmp_path / "postgres-error.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        response = client.get("/api/telemetry")

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "PostgreSQL telemetry database could not be read."
    )
    assert "unit-test-dsn-marker" not in response.text


@pytest.mark.skipif(
    not os.environ.get(POSTGRES_DSN_ENV),
    reason=f"PostgreSQL integration test needs {POSTGRES_DSN_ENV}",
)
@pytest.mark.parametrize(
    ("endpoint", "params"),
    (
        ("/api/health", None),
        ("/api/telemetry", {"limit": 1}),
        ("/api/anomaly-events", {"limit": 1}),
    ),
)
def test_postgres_dashboard_reads_match_sqlite(
    tmp_path, monkeypatch, endpoint, params
) -> None:
    database_path = tmp_path / "postgres-parity.db"
    initialize_database(database_path)
    _insert_sample(database_path, "2026-10-28T12:00:00+00:00")
    _insert_event(database_path, "2026-10-28T12:00:00+00:00")

    schema = f"stage2_test_{uuid.uuid4().hex[:16]}"
    dsn = os.environ[POSTGRES_DSN_ENV]
    copy_database(database_path, schema, dsn)
    try:
        monkeypatch.setenv(READ_BACKEND_ENV, "postgres")
        monkeypatch.setenv(POSTGRES_SCHEMA_ENV, schema)
        with _client(database_path) as postgres_client:
            postgres_response = postgres_client.get(endpoint, params=params)

        monkeypatch.setenv(READ_BACKEND_ENV, "sqlite")
        monkeypatch.setenv(POSTGRES_SCHEMA_ENV, DEFAULT_SCHEMA)
        with _client(database_path) as sqlite_client:
            sqlite_response = sqlite_client.get(endpoint, params=params)

        assert postgres_response.status_code == 200
        assert sqlite_response.status_code == 200
        assert postgres_response.json() == sqlite_response.json()
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema)
                )
            )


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
    assert "/api/experimental/live/anomaly-graphs?range_hours=" in script.text
    assert "ground truth" in page.text
    assert stylesheet.status_code == 200
    assert "metric-grid" in stylesheet.text


def _insert_phase11_18_decision(
    database_path,
    timestamp: str,
    metric: str,
    status: str,
    readiness: str = "BASELINE_READY",
) -> None:
    sidecar_path = live_database_path(database_path)
    with sqlite3.connect(sidecar_path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS phase11_18_live_decisions (
                evaluation_timestamp_utc TEXT NOT NULL,
                metric TEXT NOT NULL,
                status TEXT NOT NULL,
                readiness_state TEXT NOT NULL,
                PRIMARY KEY (evaluation_timestamp_utc, metric)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO phase11_18_live_decisions
                (evaluation_timestamp_utc, metric, status, readiness_state)
            VALUES (?, ?, ?, ?)
            """,
            (timestamp, metric, status, readiness),
        )


def test_phase11_18_graphs_aggregate_every_evaluation_by_metric_and_minute(
    tmp_path,
) -> None:
    database_path = tmp_path / "phase11-18-graphs.db"
    initialize_database(database_path)
    for timestamp, metric, status, readiness in (
        ("2026-11-06T11:59:15+00:00", "cpu", "HIGH_ANOMALY", "BASELINE_READY"),
        ("2026-11-06T11:59:30+00:00", "cpu", "HIGH_ANOMALY", "BASELINE_READY"),
        ("2026-11-06T11:59:45+00:00", "cpu", "LOW_ANOMALY", "BASELINE_READY"),
        ("2026-11-06T11:58:30+00:00", "cpu", "INSUFFICIENT_DATA", "INSUFFICIENT_DATA"),
        ("2026-11-06T12:00:00+00:00", "ram", "LOW_ANOMALY", "BASELINE_READY"),
        ("2026-11-06T12:00:15+00:00", "cpu", "INSUFFICIENT_DATA", "INSUFFICIENT_DATA"),
        ("2026-11-06T12:00:45+00:00", "cpu", "NORMAL", "BASELINE_READY"),
        ("2026-11-06T12:00:30+00:00", "tps", "NORMAL", "BASELINE_READY"),
    ):
        _insert_phase11_18_decision(
            database_path, timestamp, metric, status, readiness
        )
    _insert_sample(
        database_path,
        "2026-11-06T11:59:00+00:00",
    )
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE telemetry_samples
            SET workload_context_json = ?
            WHERE timestamp_utc = ?
            """,
            (
                json.dumps(
                    {
                        "anomaly_injected": True,
                        "demo_injection_id": "multi-metric-demo",
                        "demo_injection_metrics": json.dumps(
                            {
                                "cpu": {"direction": "HIGH", "target_value": 95},
                                "ram": {"direction": "LOW", "target_value": 5},
                            }
                        ),
                    }
                ),
                "2026-11-06T11:59:00+00:00",
            ),
        )
        connection.execute(
            """
            INSERT INTO metric_demo_injections (
                injection_id, status, requested_at_utc, duration_seconds,
                metric_targets_json, first_sample_utc
            ) VALUES (?, 'completed', ?, 30, ?, ?)
            """,
            (
                "multi-metric-demo",
                "2026-11-06T11:58:50+00:00",
                json.dumps(
                    {
                        "cpu": {"direction": "HIGH", "target_value": 95},
                        "ram": {"direction": "LOW", "target_value": 5},
                    }
                ),
                "2026-11-06T11:59:00+00:00",
            ),
        )

    with _client(database_path) as client:
        response = client.get(
            "/api/experimental/live/anomaly-graphs",
            params={"range_hours": 1},
        )

    assert response.status_code == 200
    result = response.json()
    assert result["timezone"] == "Asia/Kolkata"
    assert len(result["metrics"]["cpu"]) == 60
    by_minute = {
        metric: {point["timestamp_utc"]: point for point in points}
        for metric, points in result["metrics"].items()
    }
    cpu = by_minute["cpu"]["2026-11-06T11:59:00+00:00"]
    assert cpu["evaluations"] == 3
    assert cpu["high_count"] == 2
    assert cpu["low_count"] == 1
    assert cpu["state"] == "EVALUATED"
    cpu_insufficient_only = by_minute["cpu"]["2026-11-06T11:58:00+00:00"]
    assert cpu_insufficient_only["state"] == "INSUFFICIENT_DATA"
    cpu_insufficient = by_minute["cpu"]["2026-11-06T12:00:00+00:00"]
    assert cpu_insufficient["state"] == "MIXED"
    assert cpu_insufficient["insufficient_evaluations"] == 1
    assert cpu_insufficient["ready_evaluations"] == 1
    ram = by_minute["ram"]["2026-11-06T12:00:00+00:00"]
    assert ram["low_count"] == 1
    assert ram["evaluations"] == 1
    tps = by_minute["tps"]["2026-11-06T12:00:00+00:00"]
    assert tps["state"] == "EVALUATED"
    assert tps["high_count"] == tps["low_count"] == 0
    assert {
        (marker["metric"], marker["timestamp_utc"], marker["status"])
        for marker in result["markers"]["detections"]
    } == {
        ("cpu", "2026-11-06T11:59:15+00:00", "HIGH_ANOMALY"),
        ("cpu", "2026-11-06T11:59:30+00:00", "HIGH_ANOMALY"),
        ("cpu", "2026-11-06T11:59:45+00:00", "LOW_ANOMALY"),
        ("ram", "2026-11-06T12:00:00+00:00", "LOW_ANOMALY"),
    }
    assert result["markers"]["ground_truth"] == [
        {
            "timestamp_utc": "2026-11-06T11:59:00+00:00",
            "metric": "cpu",
            "label": "ground truth",
        },
        {
            "timestamp_utc": "2026-11-06T11:59:00+00:00",
            "metric": "ram",
            "label": "ground truth",
        },
    ]


def test_phase11_18_graphs_do_not_move_mid_range_injection_onset(tmp_path) -> None:
    database_path = tmp_path / "phase11-18-mid-injection-range.db"
    initialize_database(database_path)
    _insert_phase11_18_decision(
        database_path,
        "2026-11-06T12:00:30+00:00",
        "cpu",
        "NORMAL",
    )
    _insert_sample(database_path, "2026-11-06T11:01:10+00:00")
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE telemetry_samples
            SET workload_context_json = ?
            WHERE timestamp_utc = ?
            """,
            (
                json.dumps(
                    {
                        "anomaly_injected": True,
                        "demo_injection_id": "mid-range-injection",
                    }
                ),
                "2026-11-06T11:01:10+00:00",
            ),
        )
        connection.execute(
            """
            INSERT INTO metric_demo_injections (
                injection_id, status, requested_at_utc, duration_seconds,
                metric_targets_json, first_sample_utc, last_sample_utc
            ) VALUES (?, 'completed', ?, 30, ?, ?, ?)
            """,
            (
                "mid-range-injection",
                "2026-11-06T11:00:45+00:00",
                json.dumps({"cpu": {"direction": "HIGH", "target_value": 95}}),
                "2026-11-06T11:00:50+00:00",
                "2026-11-06T11:01:20+00:00",
            ),
        )

    with _client(database_path) as client:
        response = client.get(
            "/api/experimental/live/anomaly-graphs",
            params={"range_hours": 1},
        )

    assert response.status_code == 200
    result = response.json()
    assert result["range_start_utc"] == "2026-11-06T11:01:00+00:00"
    assert result["markers"]["ground_truth"] == []


def test_phase11_18_graphs_report_empty_and_validate_range(tmp_path) -> None:
    database_path = tmp_path / "phase11-18-empty.db"
    initialize_database(database_path)

    with _client(database_path) as client:
        response = client.get(
            "/api/experimental/live/anomaly-graphs",
            params={"range_hours": 1},
        )
        invalid_range = client.get(
            "/api/experimental/live/anomaly-graphs",
            params={"range_hours": 169},
        )

    assert response.status_code == 200
    result = response.json()
    assert all(
        point["state"] == "NO_EVALUATIONS"
        for points in result["metrics"].values()
        for point in points
    )
    assert result["markers"] == {"detections": [], "ground_truth": []}
    assert invalid_range.status_code == 422


def test_phase11_18_graphs_support_older_sidecar_columns(tmp_path) -> None:
    database_path = tmp_path / "phase11-18-legacy.db"
    initialize_database(database_path)
    with sqlite3.connect(live_database_path(database_path)) as connection:
        connection.execute(
            """
            CREATE TABLE phase11_18_live_decisions (
                evaluation_timestamp_utc TEXT NOT NULL,
                metric TEXT NOT NULL,
                status TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO phase11_18_live_decisions VALUES (?, ?, ?)",
            ("2026-11-06T12:00:30", "cpu", "HIGH_ANOMALY"),
        )

    with _client(database_path) as client:
        response = client.get(
            "/api/experimental/live/anomaly-graphs",
            params={"range_hours": 1},
        )

    assert response.status_code == 200
    cpu = next(
        point
        for point in response.json()["metrics"]["cpu"]
        if point["timestamp_utc"] == "2026-11-06T12:00:00+00:00"
    )
    assert cpu["high_count"] == 1
    assert cpu["ready_evaluations"] == 1
    assert cpu["state"] == "EVALUATED"


def test_phase11_18_graphs_aggregate_beyond_latest_five_hundred_rows(
    tmp_path,
) -> None:
    database_path = tmp_path / "phase11-18-full-range.db"
    initialize_database(database_path)
    latest = datetime.fromisoformat("2026-11-06T12:00:00+00:00")
    sidecar_path = live_database_path(database_path)
    with sqlite3.connect(sidecar_path) as connection:
        connection.execute(
            """
            CREATE TABLE phase11_18_live_decisions (
                evaluation_timestamp_utc TEXT NOT NULL,
                metric TEXT NOT NULL,
                status TEXT NOT NULL,
                readiness_state TEXT NOT NULL,
                PRIMARY KEY (evaluation_timestamp_utc, metric)
            )
            """
        )
        decisions = []
        for index in range(180):
            timestamp = (
                latest - timedelta(seconds=(179 - index) * 15)
            ).isoformat()
            decisions.extend(
                (
                    timestamp,
                    metric,
                    status,
                    "BASELINE_READY",
                )
                for metric, status in (
                    ("cpu", "HIGH_ANOMALY"),
                    ("ram", "LOW_ANOMALY"),
                    ("tps", "NORMAL"),
                )
            )
        connection.executemany(
            """
            INSERT INTO phase11_18_live_decisions
                (evaluation_timestamp_utc, metric, status, readiness_state)
            VALUES (?, ?, ?, ?)
            """,
            decisions,
        )

    with _client(database_path) as client:
        response = client.get(
            "/api/experimental/live/anomaly-graphs",
            params={"range_hours": 1},
        )

    assert response.status_code == 200
    result = response.json()
    assert sum(point["high_count"] for point in result["metrics"]["cpu"]) == 180
    assert sum(point["low_count"] for point in result["metrics"]["ram"]) == 180
    assert sum(point["evaluations"] for point in result["metrics"]["tps"]) == 180
    assert len(result["markers"]["detections"]) == 360
