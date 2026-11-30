import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from telemetry.bucket_analysis import (
    process_completed_bucket_windows,
    record_market_calendar_day,
)
from telemetry.api import create_app
from telemetry.storage import initialize_database


def _insert_analysis_fixture(
    database_path,
    *,
    ram_pct: float = 60,
    throughput_tps: int = 1000,
    flagged_target_offsets: tuple[int, ...] = (),
) -> datetime:
    india = ZoneInfo("Asia/Kolkata")
    target_end = datetime(2026, 10, 26, 10, 0, tzinfo=india).astimezone(
        timezone.utc
    )
    start = target_end - timedelta(minutes=45)
    rows = []
    for index in range(2700):
        timestamp = start + timedelta(seconds=index)
        rows.append(
            (
                timestamp.isoformat(),
                "NSE_SIM",
                50 + index % 4,
                ram_pct,
                throughput_tps,
                json.dumps(
                    {
                        "session_phase": "opening",
                        "workload_profile": "weekday_market_session",
                        "anomaly_injected": False,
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
        for offset in flagged_target_offsets:
            connection.execute(
                """
                INSERT INTO anomaly_observations (
                    timestamp_utc, workload_context_key, actual_cpu_pct,
                    expected_cpu_pct, residual_pct, dynamic_threshold_pct,
                    anomaly_score, severity, explanation
                ) VALUES (?, 'weekday_market_session', 99, 50, 49, 2, 20,
                          'high', 'diagnostic flag')
                """,
                (
                    (
                        target_end - timedelta(minutes=15)
                        + timedelta(seconds=offset)
                    ).isoformat(),
                ),
            )
    record_market_calendar_day(
        database_path,
        "2026-10-26",
        is_trading_day=True,
        source="test-calendar",
    )
    process_completed_bucket_windows(database_path, now=target_end)
    return target_end


def test_15m_api_returns_stored_analysis_newest_first_and_applies_limit(
    tmp_path,
) -> None:
    database_path = tmp_path / "analysis-api.db"
    initialize_database(database_path)
    target_end = _insert_analysis_fixture(database_path)

    with TestClient(create_app(database_path)) as client:
        response = client.get("/api/telemetry/15m", params={"limit": 1})

    assert response.status_code == 200
    result = response.json()
    assert result["count"] == 1
    item = result["items"][0]
    assert item["target_end_utc"] == target_end.isoformat()
    assert item["target_start_utc"] == "2026-10-26T04:15:00+00:00"
    assert item["reference_end_utc"] is None
    assert item["reference_sample_count"] is None
    assert item["target_sample_count"] == 900
    assert item["baseline_bucket_count"] == 0
    assert item["readiness_state"] == "INSUFFICIENT_DATA"
    assert item["official_decision_status"] == "INSUFFICIENT_DATA"
    assert item["target_cpu_median_pct"] == 51.5
    assert item["target_start_ist"] == "2026-10-26T09:45:00+05:30"
    assert item["target_end_ist"] == "2026-10-26T10:00:00+05:30"
    assert item["target_coverage_pct"] == 100
    assert item["status"] == "INSUFFICIENT_DATA"


def test_15m_api_filters_by_trading_date_session_and_status(tmp_path) -> None:
    database_path = tmp_path / "analysis-filters.db"
    initialize_database(database_path)
    _insert_analysis_fixture(database_path)

    with TestClient(create_app(database_path)) as client:
        matching = client.get(
            "/api/telemetry/15m",
            params={
                "trading_date": "2026-10-26",
                "session": "opening",
                "status": "INSUFFICIENT_DATA",
            },
        )
        different_status = client.get(
            "/api/telemetry/15m",
            params={"status": "ANOMALOUS"},
        )
        invalid_session = client.get(
            "/api/telemetry/15m", params={"session": "midday"}
        )

    assert matching.status_code == 200
    assert matching.json()["count"] == 3
    assert all(
        item["session_label"] == "opening"
        and item["status"] == "INSUFFICIENT_DATA"
        for item in matching.json()["items"]
    )
    assert different_status.status_code == 200
    assert different_status.json()["items"] == []
    assert invalid_session.status_code == 422


def test_per_second_flags_and_context_metrics_do_not_change_official_bucket_state(
    tmp_path,
) -> None:
    results = []
    for name, ram_pct, throughput_tps, flag_offsets in (
        ("clean", 40, 100, ()),
        ("diagnostic-flags", 99, 9000, tuple(range(100))),
    ):
        database_path = tmp_path / f"{name}.db"
        initialize_database(database_path)
        _insert_analysis_fixture(
            database_path,
            ram_pct=ram_pct,
            throughput_tps=throughput_tps,
            flagged_target_offsets=flag_offsets,
        )
        with TestClient(create_app(database_path)) as client:
            response = client.get("/api/telemetry/15m", params={"limit": 1})
        assert response.status_code == 200
        results.append(response.json()["items"][0])

    clean, diagnostic = results
    assert clean["status"] == diagnostic["status"] == "INSUFFICIENT_DATA"
    assert (
        clean["official_decision_status"]
        == diagnostic["official_decision_status"]
        == "INSUFFICIENT_DATA"
    )
    assert clean["target_cpu_median_pct"] == diagnostic["target_cpu_median_pct"]
    assert clean["baseline_cpu_median_pct"] == diagnostic["baseline_cpu_median_pct"]
    assert clean["target_ram_mean_pct"] != diagnostic["target_ram_mean_pct"]
    assert (
        clean["target_throughput_mean_tps"]
        != diagnostic["target_throughput_mean_tps"]
    )


def test_ready_baseline_exposes_cpu_decision_and_scoring_metadata(
    tmp_path,
) -> None:
    database_path = tmp_path / "ready-baseline-api.db"
    initialize_database(database_path)
    candidate_day = date(2026, 10, 23)
    selected = 0
    while selected < 7:
        if candidate_day.weekday() < 5:
            record_market_calendar_day(
                database_path,
                candidate_day,
                is_trading_day=True,
                source="test-calendar",
            )
            local_start = datetime.combine(
                candidate_day,
                datetime.strptime("09:45", "%H:%M").time(),
                tzinfo=ZoneInfo("Asia/Kolkata"),
            )
            bucket_start = local_start.astimezone(timezone.utc)
            with sqlite3.connect(database_path) as connection:
                connection.execute(
                    """
                    INSERT INTO telemetry_buckets_15m (
                        data_origin, bucket_start_utc, bucket_end_utc,
                        trading_date, session_phase, slot_start_local,
                        sample_count, unique_second_count,
                        expected_sample_count, coverage_pct, invalid_count,
                        duplicate_second_count, injected_sample_count,
                        cpu_mean_pct, cpu_median_pct, cpu_max_pct, cpu_mad_pct,
                        ram_mean_pct, throughput_mean_tps, is_complete,
                        is_contaminated, is_trading_day, aggregated_at_utc
                    ) VALUES (
                        'live', ?, ?, ?, 'opening', '09:45', 900, 900, 900,
                        100, 0, 0, 0, ?, ?, ?, 1, 60, 1000, 1, 0, 1, ?
                    )
                    """,
                    (
                        bucket_start.isoformat(),
                        (bucket_start + timedelta(minutes=15)).isoformat(),
                        candidate_day.isoformat(),
                        50.0 + selected,
                        50.0 + selected,
                        50.0 + selected,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
            selected += 1
        candidate_day -= timedelta(days=1)

    record_market_calendar_day(
        database_path,
        "2026-10-26",
        is_trading_day=True,
        source="test-calendar",
    )
    _insert_analysis_fixture(database_path)
    with TestClient(create_app(database_path)) as client:
        response = client.get("/api/telemetry/15m", params={"limit": 1})

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["readiness_state"] == "BASELINE_READY"
    assert item["baseline_bucket_count"] == 7
    assert item["baseline_search_trading_days"] == 7
    assert item["baseline_cpu_median_pct"] == 53
    assert item["official_decision_status"] == "NORMAL"
    assert item["status"] == "NORMAL"
    assert item["anomaly_score"] is not None
    assert item["score_threshold"] is not None
    assert item["scoring_version"].startswith("cpu-median-mad-v1")
    assert item["reference_start_utc"] is None


def test_15m_api_rejects_invalid_limits_and_reports_missing_analysis_schema(
    tmp_path,
) -> None:
    database_path = tmp_path / "analysis-api-schema.db"
    initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute("DROP TABLE telemetry_buckets_15m")

    with TestClient(create_app(database_path)) as client:
        assert client.get(
            "/api/telemetry/15m", params={"limit": 0}
        ).status_code == 422
        assert client.get(
            "/api/telemetry/15m", params={"limit": 501}
        ).status_code == 422
        missing_schema = client.get("/api/telemetry/15m")

    assert missing_schema.status_code == 503
