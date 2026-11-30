from datetime import date, datetime, time, timedelta, timezone
import json
import sqlite3
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.bucket_analysis import (
    BucketSummary,
    classify_session_bucket,
    process_completed_bucket_windows,
    persist_bucket_summary,
    record_market_calendar_day,
)
from telemetry.storage import initialize_database


INDIA = ZoneInfo("Asia/Kolkata")
BASELINE_METRICS = {"cpu": 50.0, "ram": 60.0, "tps": 1000.0}


def _bucket_summary(day: date, slot: time = time(9, 15)) -> BucketSummary:
    local_start = datetime.combine(day, slot, tzinfo=INDIA)
    identity = classify_session_bucket(local_start)
    assert identity is not None
    return BucketSummary(
        data_origin="live",
        identity=identity,
        sample_count=900,
        unique_second_count=900,
        expected_sample_count=900,
        coverage_pct=100.0,
        invalid_count=0,
        duplicate_second_count=0,
        injected_sample_count=0,
        cpu_mean_pct=BASELINE_METRICS["cpu"],
        cpu_median_pct=BASELINE_METRICS["cpu"],
        cpu_max_pct=BASELINE_METRICS["cpu"],
        cpu_mad_pct=0.0,
        ram_mean_pct=BASELINE_METRICS["ram"],
        throughput_mean_tps=BASELINE_METRICS["tps"],
        is_complete=True,
        is_contaminated=False,
        is_trading_day=True,
        eligible_for_baseline=True,
        aggregated_at_utc="2026-11-03T00:00:00+00:00",
        cpu_valid_sample_count=900,
        ram_valid_sample_count=900,
        throughput_valid_sample_count=900,
        ram_median_pct=BASELINE_METRICS["ram"],
        throughput_median_tps=BASELINE_METRICS["tps"],
    )


def _seed_history(database_path, target_day: date, slot: time) -> None:
    current = target_day - timedelta(days=1)
    days: list[date] = []
    while len(days) < 7:
        if current.weekday() < 5:
            days.append(current)
        current -= timedelta(days=1)
    for day in days:
        record_market_calendar_day(
            database_path, day, is_trading_day=True, source="phase11-test"
        )
        persist_bucket_summary(database_path, _bucket_summary(day, slot))
    record_market_calendar_day(
        database_path, target_day, is_trading_day=True, source="phase11-test"
    )


def _insert_target_bucket(
    database_path,
    bucket_start: datetime,
    values: dict[str, float],
    *,
    invalid_cpu_offset: int | None = None,
) -> None:
    rows = []
    for offset in range(900):
        cpu = values["cpu"]
        if offset == invalid_cpu_offset:
            cpu = 101.0
        rows.append(
            (
                (bucket_start + timedelta(seconds=offset)).isoformat(),
                "NSE_SIM",
                cpu,
                values["ram"],
                int(values["tps"]),
                json.dumps(
                    {
                        "session_phase": "opening",
                        "data_origin": "live",
                        "anomaly_injected": False,
                    }
                ),
            )
        )
    with sqlite3.connect(database_path) as connection:
        if invalid_cpu_offset is not None:
            connection.execute("PRAGMA ignore_check_constraints = ON")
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


def _run_target(
    tmp_path,
    changes,
    *,
    bucket_count=1,
    invalid_cpu_offset=None,
    invalidate_cpu_history=False,
):
    database_path = tmp_path / "metric-detection.db"
    initialize_database(database_path)
    target_day = date(2026, 11, 2)
    slot = time(9, 15)
    target_start = datetime.combine(target_day, slot, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    for index in range(bucket_count):
        target_slot = (
            target_start + timedelta(minutes=15 * index)
        ).astimezone(INDIA).time()
        _seed_history(database_path, target_day, target_slot)
    if invalidate_cpu_history:
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                """
                UPDATE telemetry_buckets_15m
                SET cpu_valid_sample_count = 0, cpu_median_pct = NULL
                WHERE bucket_start_utc = (
                    SELECT MIN(bucket_start_utc) FROM telemetry_buckets_15m
                    WHERE trading_date < ? AND slot_start_local = '09:15'
                )
                """,
                (target_day.isoformat(),),
            )
    values = {**BASELINE_METRICS, **changes}
    for index in range(bucket_count):
        _insert_target_bucket(
            database_path,
            target_start + timedelta(minutes=15 * index),
            values,
            invalid_cpu_offset=invalid_cpu_offset if index == 0 else None,
        )
    target_end = target_start + timedelta(minutes=15 * bucket_count)
    assert process_completed_bucket_windows(database_path, now=target_end) >= 1
    return database_path, target_end


@pytest.mark.parametrize(
    ("changes", "expected"),
    (
        (
            {"cpu": 80.0},
            {"cpu": "HIGH_ANOMALY", "ram": "NORMAL", "tps": "NORMAL"},
        ),
        (
            {"ram": 40.0},
            {"cpu": "NORMAL", "ram": "LOW_ANOMALY", "tps": "NORMAL"},
        ),
        (
            {"tps": 2000.0},
            {"cpu": "NORMAL", "ram": "NORMAL", "tps": "HIGH_ANOMALY"},
        ),
        (
            {"cpu": 80.0, "ram": 75.0, "tps": 2000.0},
            {
                "cpu": "HIGH_ANOMALY",
                "ram": "HIGH_ANOMALY",
                "tps": "HIGH_ANOMALY",
            },
        ),
    ),
)
def test_metric_events_are_automatic_and_independent(
    tmp_path, changes, expected
) -> None:
    database_path, target_end = _run_target(tmp_path, changes)

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT metric, status, score, high_score, low_score,
                   baseline_median, score_threshold,
                   consecutive_anomaly_count,
                   consecutive_anomaly_duration_seconds
            FROM metric_bucket_decisions_15m
            WHERE bucket_end_utc = ?
            """,
            (target_end.isoformat(),),
        ).fetchall()
    decisions = {row[0]: row[1] for row in rows}

    assert decisions == expected
    assert len(rows) == 3
    for metric, status, score, high, low, median, threshold, count, duration in rows:
        assert median is not None
        assert threshold > 0
        if status.endswith("_ANOMALY"):
            assert score is not None and score >= threshold
            assert high is not None and low is not None
            assert count == 1
            assert duration == 900
        else:
            assert count == duration == 0

    with TestClient(create_app(database_path)) as client:
        response = client.get("/api/telemetry/15m", params={"limit": 1})
    assert response.status_code == 200
    api_decisions = response.json()["items"][0]["metric_decisions"]
    assert {metric: value["status"] for metric, value in api_decisions.items()} == expected
    requested_directions = {
        status for status in expected.values() if status.endswith("_ANOMALY")
    }
    for direction in requested_directions:
        filtered = client.get(
            "/api/telemetry/15m", params={"status": direction}
        )
        assert filtered.status_code == 200
        assert filtered.json()["count"] == 1


def test_consecutive_duration_is_tracked_per_metric_without_delaying_first_event(
    tmp_path,
) -> None:
    database_path, target_end = _run_target(
        tmp_path, {"cpu": 80.0}, bucket_count=2
    )

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT metric, consecutive_anomaly_count,
                   consecutive_anomaly_duration_seconds
            FROM metric_bucket_decisions_15m
            WHERE status = 'HIGH_ANOMALY'
            ORDER BY bucket_start_utc
            """
        ).fetchall()

    assert rows == [("cpu", 1, 900), ("cpu", 2, 1800)]
    with TestClient(create_app(database_path)) as client:
        result = client.get(
            "/api/telemetry/15m", params={"limit": 1}
        ).json()["items"][0]["metric_decisions"]["cpu"]
    assert result["consecutive_anomaly_count"] == 2
    assert result["consecutive_anomaly_duration_seconds"] == 1800
    assert target_end.isoformat().endswith("+00:00")


def test_one_invalid_metric_does_not_suppress_other_metric_decisions(tmp_path) -> None:
    database_path, target_end = _run_target(
        tmp_path,
        {"ram": 80.0},
        invalid_cpu_offset=0,
    )

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT metric, status FROM metric_bucket_decisions_15m
            WHERE bucket_end_utc = ?
            """,
            (target_end.isoformat(),),
        ).fetchall()

    assert dict(rows) == {
        "cpu": "NORMAL",
        "ram": "HIGH_ANOMALY",
        "tps": "NORMAL",
    }


def test_invalid_metric_history_only_reduces_its_own_readiness(tmp_path) -> None:
    database_path, target_end = _run_target(
        tmp_path,
        {"ram": 80.0},
        invalidate_cpu_history=True,
    )

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT metric, readiness_state, status, selected_bucket_count
            FROM metric_bucket_decisions_15m
            WHERE bucket_end_utc = ?
            """,
            (target_end.isoformat(),),
        ).fetchall()

    assert {
        metric: (readiness, status, count)
        for metric, readiness, status, count in rows
    } == {
        "cpu": ("WARMING_UP", "WARMING_UP", 6),
        "ram": ("BASELINE_READY", "HIGH_ANOMALY", 7),
        "tps": ("BASELINE_READY", "NORMAL", 7),
    }
