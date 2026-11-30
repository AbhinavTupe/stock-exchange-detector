from datetime import date, datetime, time, timedelta, timezone
import json
import sqlite3
import threading
import time as time_module
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.config import WorkerConfig, parse_market_sessions
from telemetry.bucket_analysis import (
    aggregate_15m_bucket,
    persist_bucket_summary,
    process_completed_bucket_windows,
    record_market_calendar_day,
)
from telemetry.experimental_shadow import (
    process_shadow_completed_buckets,
    shadow_database_path,
)
import telemetry.experimental_shadow as shadow_module
from telemetry.phase11_14_fixture import create_fixture
from telemetry.storage import initialize_database
from telemetry.worker import run_worker


INDIA = ZoneInfo("Asia/Kolkata")
METRICS = ("cpu", "ram", "tps")


def _insert_completed_bucket(
    database_path,
    trading_day: date,
    *,
    injected_metric: str | None = None,
) -> datetime:
    record_market_calendar_day(
        database_path,
        trading_day,
        is_trading_day=True,
        source="phase11.14-disposable-test-fixture",
    )
    bucket_start = datetime.combine(
        trading_day, time(9, 15), tzinfo=INDIA
    ).astimezone(timezone.utc)
    target_values = {
        "cpu": 95.0 if injected_metric == "cpu" else 40.0,
        "ram": 99.0 if injected_metric == "ram" else 50.0,
        "tps": 20000 if injected_metric == "tps" else 1000,
    }
    injected = injected_metric is not None
    rows = [
        (
            (bucket_start + timedelta(seconds=index)).isoformat(),
            "NSE_SIM",
            target_values["cpu"],
            target_values["ram"],
            target_values["tps"],
            json.dumps(
                {
                    "session_phase": "opening",
                    "workload_profile": "weekday_market_session",
                    "anomaly_injected": injected,
                }
            ),
        )
        for index in range(900)
    ]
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
    summary = aggregate_15m_bucket(
        database_path,
        bucket_start,
        as_of_utc=bucket_start + timedelta(minutes=15),
    )
    persist_bucket_summary(database_path, summary)
    return bucket_start


def _fixture_database(database_path, injected_metric: str) -> datetime:
    initialize_database(database_path)
    target_day = date(2026, 10, 30)
    prior_days = []
    candidate = target_day - timedelta(days=1)
    while len(prior_days) < 7:
        if candidate.weekday() < 5:
            prior_days.append(candidate)
        candidate -= timedelta(days=1)
    for day in reversed(prior_days):
        _insert_completed_bucket(database_path, day)
    target_start = _insert_completed_bucket(
        database_path, target_day, injected_metric=injected_metric
    )
    target_end = target_start + timedelta(minutes=15)
    process_completed_bucket_windows(
        database_path,
        now=target_end + timedelta(seconds=1),
    )
    return target_start


def test_cpu_ram_tps_shadow_independently_scores_injected_targets(tmp_path) -> None:
    for injected_metric in METRICS:
        database_path = tmp_path / f"{injected_metric}-shadow.db"
        target_start = _fixture_database(database_path, injected_metric)
        with sqlite3.connect(database_path) as connection:
            original_sample_count = connection.execute(
                "SELECT COUNT(*) FROM telemetry_samples"
            ).fetchone()[0]
            official_count = connection.execute(
                "SELECT COUNT(*) FROM metric_bucket_decisions_15m"
            ).fetchone()[0]
        assert original_sample_count == 8 * 900

        assert process_shadow_completed_buckets(database_path) == 24
        assert process_shadow_completed_buckets(database_path) == 0
        sidecar = shadow_database_path(database_path)
        with sqlite3.connect(sidecar) as connection:
            results = {
                row[0]: row[1:]
                for row in connection.execute(
                    """
                    SELECT metric, experimental_status, readiness_state,
                           direction, agreement, baseline_bucket_count,
                           target_contaminated, isolation_forest_status,
                           model_agreement, model_training_sample_count
                    FROM shadow_decisions
                    WHERE bucket_start_utc = ?
                    """,
                    (target_start.isoformat(),),
                )
            }
        status = results[injected_metric]
        assert status[0] == "HIGH_ANOMALY"
        assert status[1] == "BASELINE_READY"
        assert status[2] == "HIGH"
        assert status[4] == 7
        assert status[5] == 1
        assert status[6] in {"NORMAL", "HIGH_ANOMALY"}
        assert status[3] in {"AGREE", "DISAGREE", "UNAVAILABLE"}
        assert status[7] in {"AGREE", "DISAGREE", "UNAVAILABLE"}
        assert status[8] == 7 * 900
        with sqlite3.connect(database_path) as connection:
            assert connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert connection.execute(
                "SELECT COUNT(*) FROM telemetry_samples"
            ).fetchone()[0] == original_sample_count
            assert connection.execute(
                "SELECT COUNT(*) FROM metric_bucket_decisions_15m"
            ).fetchone()[0] == official_count
            assert connection.execute("SELECT COUNT(*) FROM anomaly_events").fetchone()[0] == 0


def test_shadow_api_is_read_only_and_dashboard_exposes_separate_section(
    tmp_path, monkeypatch
) -> None:
    database_path = tmp_path / "shadow-api.db"
    target_start = _fixture_database(database_path, "cpu")
    monkeypatch.setenv("PHASE11_14_ENABLE_SHADOW_DEMO", "1")
    process_shadow_completed_buckets(database_path)
    app = create_app(database_path)

    with TestClient(app) as client:
        page = client.get("/dashboard/")
        first = client.get("/api/experimental/15m?limit=1")
        second = client.get("/api/experimental/15m?limit=1")

    assert page.status_code == 200
    assert "Phase 11.10 + Isolation Forest" in page.text
    assert first.status_code == second.status_code == 200
    response = first.json()
    assert response["enabled"] is True
    assert "NOT PRODUCTION APPROVED" in response["label"]
    assert response["items"][0]["bucket_start_utc"] == target_start.isoformat()
    cpu_result = response["items"][0]["metrics"]["cpu"]
    assert cpu_result["primary_status"] == "HIGH_ANOMALY"
    assert cpu_result["isolation_forest_status"] in {"NORMAL", "HIGH_ANOMALY"}
    assert cpu_result["model_agreement"] in {"AGREE", "DISAGREE"}
    assert cpu_result["model_training_sample_count"] == 7 * 900
    assert cpu_result["official_status"] in {
        "NORMAL",
        "HIGH_ANOMALY",
        "LOW_ANOMALY",
        "UNAVAILABLE",
    }
    assert cpu_result["agreement"] in {"AGREE", "DISAGREE", "UNAVAILABLE"}
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    with sqlite3.connect(shadow_database_path(database_path)) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM shadow_decisions"
        ).fetchone()[0] == 24
        legacy_fields = connection.execute(
            """
            SELECT official_status, official_score, agreement, model_agreement
            FROM shadow_decisions
            WHERE bucket_start_utc = ? AND metric = 'cpu'
            """,
            (target_start.isoformat(),),
        ).fetchone()
    assert cpu_result["official_status"] == legacy_fields[0]
    assert cpu_result["official_score"] == legacy_fields[1]
    assert cpu_result["agreement"] == legacy_fields[2]
    assert cpu_result["model_agreement"] == legacy_fields[3]


def test_disposable_fixture_is_never_reported_as_live_telemetry(
    tmp_path, monkeypatch
) -> None:
    database_path = create_fixture(tmp_path / "disposable-fixture.db")
    monkeypatch.setenv("PHASE11_14_ENABLE_SHADOW_DEMO", "1")
    monkeypatch.setenv("PHASE11_14_DISPOSABLE_FIXTURE", "1")
    with TestClient(create_app(database_path)) as client:
        health = client.get("/api/health")
        shadow = client.get("/api/experimental/15m?limit=3")

    assert health.status_code == 200
    assert health.json()["mode"] == "DISPOSABLE TEST FIXTURE"
    assert shadow.status_code == 200
    assert shadow.json()["data_mode"] == (
        "DISPOSABLE TEST FIXTURE — NOT LIVE TELEMETRY"
    )
    assert all(
        item["data_origin"] == "historical_synthetic"
        for item in shadow.json()["items"]
    )
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def test_shadow_worker_does_not_block_primary_telemetry_writes(
    tmp_path, monkeypatch
) -> None:
    database_path = tmp_path / "worker-continuity.db"
    initialize_database(database_path)
    monkeypatch.setenv("PHASE11_14_ENABLE_SHADOW_DEMO", "1")
    processing_started = shadow_module.threading.Event()
    release_processing = shadow_module.threading.Event()

    def blocked_shadow_cycle(_database_path) -> int:
        assert _database_path == database_path
        processing_started.set()
        assert release_processing.wait(timeout=5)
        return 0

    monkeypatch.setattr(
        shadow_module, "process_shadow_completed_buckets", blocked_shadow_cycle
    )
    stop_event, trigger_event, thread = shadow_module.start_shadow_analysis_scheduler(
        database_path
    )
    try:
        assert processing_started.wait(timeout=2)
        with sqlite3.connect(database_path, timeout=1) as connection:
            connection.execute(
                """
                INSERT INTO telemetry_samples (
                    timestamp_utc, source_label, cpu_utilization_pct,
                    ram_utilization_pct, transaction_throughput_tps,
                    workload_context_json
                ) VALUES (
                    '2026-10-30T04:00:00+00:00', 'NSE_SIM',
                    40, 50, 1000, '{}'
                )
                """
            )
        release_processing.set()
    finally:
        release_processing.set()
        stop_event.set()
        trigger_event.set()
        thread.join(timeout=2)
    assert not thread.is_alive()
    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone()[0] == 1


def test_real_worker_keeps_one_second_samples_with_shadow_enabled(
    tmp_path, monkeypatch
) -> None:
    database_path = tmp_path / "live-worker-disposable.db"
    monkeypatch.setenv("PHASE11_14_ENABLE_SHADOW_DEMO", "1")
    stop_event = threading.Event()
    result: list[int] = []
    failures: list[BaseException] = []
    config = WorkerConfig(
        database_path=str(database_path),
        sample_interval_seconds=1,
        market_sessions=parse_market_sessions("09:15-15:30"),
    )

    def run() -> None:
        try:
            result.append(
                run_worker(
                    config,
                    database_path,
                    stop_event=stop_event,
                )
            )
        except BaseException as error:
            failures.append(error)

    thread = threading.Thread(target=run, name="phase11-14-worker-test")
    thread.start()
    deadline = time_module.monotonic() + 12
    timestamps = []
    while time_module.monotonic() < deadline:
        if database_path.exists():
            with sqlite3.connect(database_path) as connection:
                timestamps = [
                    row[0]
                    for row in connection.execute(
                        "SELECT timestamp_utc FROM telemetry_samples "
                        "ORDER BY timestamp_utc"
                    )
                ]
            if len(timestamps) >= 3:
                break
        time_module.sleep(0.1)
    stop_event.set()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert not failures
    assert result == [0]
    assert len(timestamps) >= 3
    intervals = [
        (
            datetime.fromisoformat(later) - datetime.fromisoformat(earlier)
        ).total_seconds()
        for earlier, later in zip(timestamps[:3], timestamps[1:3])
    ]
    assert all(0.8 <= interval <= 1.2 for interval in intervals)
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
