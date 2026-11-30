from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import pytest

from telemetry.api import create_app
import telemetry.short_window as short_window
from telemetry.short_window import (
    ShortWindowDecision,
    confirm_gradual_drift,
    evaluate_short_window,
    process_completed_short_windows,
)
from telemetry.storage import initialize_database
from telemetry.bucket_analysis import record_market_calendar_day


INDIA = ZoneInfo("Asia/Kolkata")


def _insert_samples(database_path, start, count, *, cpu, ram=60.0, tps=1000, injected=False):
    rows = []
    for offset in range(count):
        rows.append(
            (
                (start + timedelta(seconds=offset)).isoformat(),
                "NSE_SIM",
                cpu,
                ram,
                tps,
                json.dumps(
                    {
                        "session_phase": "opening",
                        "data_origin": "live",
                        "anomaly_injected": injected,
                    }
                ),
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


def _seed_database(tmp_path):
    database_path = tmp_path / "short-window.db"
    initialize_database(database_path)
    target_day = date(2026, 11, 2)
    record_market_calendar_day(
        database_path, target_day, is_trading_day=True, source="short-window-test"
    )
    local_slot = datetime.combine(target_day, datetime.strptime("09:15", "%H:%M").time(), tzinfo=INDIA)
    target_start = local_slot.astimezone(timezone.utc)
    current = target_day - timedelta(days=1)
    seeded = 0
    while seeded < 7:
        if current.weekday() < 5:
            record_market_calendar_day(
                database_path, current, is_trading_day=True, source="short-window-test"
            )
            local_start = datetime.combine(
                current, datetime.strptime("09:15", "%H:%M").time(), tzinfo=INDIA
            ).astimezone(timezone.utc)
            _insert_samples(database_path, local_start, 300, cpu=50.0)
            seeded += 1
        current -= timedelta(days=1)
    return database_path, target_start


def test_short_window_detects_complete_multi_metric_warning_and_exposes_api(tmp_path):
    database_path, target_start = _seed_database(tmp_path)
    _insert_samples(
        database_path,
        target_start,
        300,
        cpu=90.0,
        ram=90.0,
        tps=6000,
        injected=True,
    )
    end = target_start + timedelta(minutes=5)

    decisions = evaluate_short_window(str(database_path), end)
    assert {metric: decision.status for metric, decision in decisions.items()} == {
        "cpu": "EARLY_WARNING",
        "ram": "EARLY_WARNING",
        "tps": "EARLY_WARNING",
    }
    assert all(decision.readiness_state == "BASELINE_READY" for decision in decisions.values())
    assert all(decision.sample_count == 300 for decision in decisions.values())
    assert all(decision.drift_confirmed is False for decision in decisions.values())

    assert process_completed_short_windows(str(database_path), now=end) >= 1
    with TestClient(create_app(database_path)) as client:
        response = client.get("/api/telemetry/early-warnings", params={"limit": 3})
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 3
    assert {item["status"] for item in items} == {"EARLY_WARNING"}

    with sqlite3.connect(database_path) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM short_window_decisions WHERE window_end_utc = ?",
            (end.isoformat(),),
        ).fetchone()[0]
    assert count == 3
    assert process_completed_short_windows(str(database_path), now=end) == 0


def test_early_warning_api_only_processes_latest_window(tmp_path, monkeypatch):
    database_path = tmp_path / "early-warning-api.db"
    initialize_database(database_path)
    calls = []

    def record_processing_call(path, **kwargs):
        calls.append((path, kwargs))
        return 0

    monkeypatch.setattr(
        "telemetry.api.process_completed_short_windows",
        record_processing_call,
    )
    with TestClient(create_app(database_path)) as client:
        response = client.get("/api/telemetry/early-warnings")

    assert response.status_code == 200
    assert calls == [(database_path, {"only_latest": True})]


def test_short_window_rejects_incomplete_target_without_warning(tmp_path):
    database_path, target_start = _seed_database(tmp_path)
    _insert_samples(database_path, target_start, 60, cpu=90.0, ram=90.0, tps=6000)

    decisions = evaluate_short_window(
        str(database_path), target_start + timedelta(minutes=5)
    )
    assert all(decision.status == "INSUFFICIENT_DATA" for decision in decisions.values())
    assert all(decision.coverage_pct == 20.0 for decision in decisions.values())


def test_short_window_detects_one_minute_sustained_extreme(tmp_path):
    database_path, target_start = _seed_database(tmp_path)
    _insert_samples(
        database_path,
        target_start,
        60,
        cpu=95.0,
        ram=60.0,
        tps=1000,
        injected=True,
    )
    _insert_samples(
        database_path,
        target_start + timedelta(minutes=1),
        240,
        cpu=50.0,
        ram=60.0,
        tps=1000,
    )

    decision = evaluate_short_window(
        str(database_path), target_start + timedelta(minutes=5)
    )["cpu"]

    assert decision.status == "EARLY_WARNING"
    assert decision.score is not None
    assert "one-minute extreme" in decision.explanation


@pytest.mark.parametrize("high", (True, False))
def test_sustained_extreme_requires_exactly_60_consecutive_seconds(high):
    boundary = 80.0 if high else 20.0
    extreme = boundary if high else boundary
    values = [(second, extreme) for second in range(60)]

    assert short_window._has_sustained_extreme(
        values, 50.0, 5.0, 6.0, high=high
    )
    assert not short_window._has_sustained_extreme(
        values[:-1], 50.0, 5.0, 6.0, high=high
    )


@pytest.mark.parametrize(
    "values",
    (
        [(second * 1.5, 80.0) for second in range(60)],
        [(second, 80.0) for second in range(30)]
        + [(second + 61, 80.0) for second in range(30)],
        [(second, 80.0) for second in range(30)]
        + [(second + 31, 80.0) for second in range(30)],
        [(second, 80.0) for second in range(59)]
        + [(58, 80.0)],
        [(second, 80.0 if second < 30 or second >= 31 else 50.0) for second in range(60)],
    ),
)
def test_sustained_extreme_rejects_gaps_duplicates_and_interruptions(values):
    normalized = [(int(timestamp), value) for timestamp, value in values]
    assert not short_window._has_sustained_extreme(
        normalized, 50.0, 5.0, 6.0, high=True
    )


def test_sustained_extreme_accepts_out_of_order_input():
    values = [(second, 80.0) for second in reversed(range(60))]

    assert short_window._has_sustained_extreme(
        values, 50.0, 5.0, 6.0, high=True
    )


def test_target_metric_coverage_is_independent(monkeypatch, tmp_path):
    database_path, target_start = _seed_database(tmp_path)
    target_epoch = int(target_start.timestamp())

    def fake_read_values(connection, start, end, metric, database_origin, *, exclude_injected):
        if start == target_start:
            count = 300 if metric != "ram" else 60
            return ([(target_epoch + i, 90.0) for i in range(count)], count, 0)
        return ([(int(start.timestamp()) + i, 50.0) for i in range(300)], 300, 0)

    monkeypatch.setattr(short_window, "_read_values", fake_read_values)
    decisions = evaluate_short_window(
        str(database_path), target_start + timedelta(minutes=5)
    )

    assert decisions["cpu"].readiness_state == "BASELINE_READY"
    assert decisions["tps"].readiness_state == "BASELINE_READY"
    assert decisions["ram"].readiness_state == "INSUFFICIENT_DATA"


def test_target_metric_coverage_accepts_exact_minimum(monkeypatch, tmp_path):
    database_path, target_start = _seed_database(tmp_path)
    target_epoch = int(target_start.timestamp())

    def fake_read_values(connection, start, end, metric, database_origin, *, exclude_injected):
        if start == target_start:
            return ([(target_epoch + i, 90.0) for i in range(270)], 270, 0)
        return ([(int(start.timestamp()) + i, 50.0) for i in range(300)], 300, 0)

    monkeypatch.setattr(short_window, "_read_values", fake_read_values)
    decisions = evaluate_short_window(
        str(database_path), target_start + timedelta(minutes=5)
    )

    assert all(
        decision.readiness_state == "BASELINE_READY"
        for decision in decisions.values()
    )


def test_target_metric_coverage_does_not_count_missing_or_invalid_values(
    monkeypatch, tmp_path
):
    database_path, target_start = _seed_database(tmp_path)
    target_epoch = int(target_start.timestamp())

    def fake_read_values(connection, start, end, metric, database_origin, *, exclude_injected):
        if start == target_start:
            return ([(target_epoch, 90.0)], 300, 0)
        return ([(int(start.timestamp()) + i, 50.0) for i in range(300)], 300, 0)

    monkeypatch.setattr(short_window, "_read_values", fake_read_values)
    decision = evaluate_short_window(
        str(database_path), target_start + timedelta(minutes=5)
    )["cpu"]

    assert decision.readiness_state == "INSUFFICIENT_DATA"


@pytest.mark.parametrize(
    ("metric", "values"),
    (
        ("cpu", {"cpu": 90.0, "ram": 60.0, "tps": 1000}),
        ("cpu", {"cpu": 10.0, "ram": 60.0, "tps": 1000}),
        ("ram", {"cpu": 50.0, "ram": 90.0, "tps": 1000}),
        ("ram", {"cpu": 50.0, "ram": 15.0, "tps": 1000}),
        ("tps", {"cpu": 50.0, "ram": 60.0, "tps": 6000}),
        ("tps", {"cpu": 50.0, "ram": 60.0, "tps": 0}),
    ),
)
def test_short_window_direction_matrix_detects_supported_high_and_low_cases(
    tmp_path, metric, values
):
    database_path, target_start = _seed_database(tmp_path)
    _insert_samples(
        database_path,
        target_start,
        300,
        cpu=values["cpu"],
        ram=values["ram"],
        tps=values["tps"],
        injected=True,
    )
    decisions = evaluate_short_window(
        str(database_path), target_start + timedelta(minutes=5)
    )
    assert decisions[metric].status == "EARLY_WARNING"
    assert decisions[metric].readiness_state == "BASELINE_READY"


def test_gradual_confirmation_requires_two_same_direction_warnings(tmp_path):
    database_path, target_start = _seed_database(tmp_path)
    _insert_samples(database_path, target_start, 300, cpu=80.0)
    first = evaluate_short_window(str(database_path), target_start + timedelta(minutes=5))["cpu"]
    second = ShortWindowDecision(**{**first.__dict__, "window_start_utc": "next", "window_end_utc": "next-end"})
    assert first.status == "EARLY_WARNING"
    assert confirm_gradual_drift([first]) is False
    assert confirm_gradual_drift([first, second]) is True
    assert confirm_gradual_drift([first, ShortWindowDecision(**{**second.__dict__, "high_score": -1.0, "low_score": 10.0})]) is False
