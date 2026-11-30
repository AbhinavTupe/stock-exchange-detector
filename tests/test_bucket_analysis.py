from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from telemetry.bucket_analysis import (
    BucketIdentity,
    BucketSummary,
    aggregate_15m_bucket,
    build_historical_cpu_baseline,
    classify_session_bucket,
    load_market_calendar_csv,
    process_completed_bucket_windows,
    persist_bucket_summary,
    persist_historical_cpu_baseline,
    record_market_calendar_day,
    trading_bucket_starts,
)
from telemetry.storage import initialize_database, initialize_simulation_database
from telemetry.market_calendar_2026 import (
    MUHURAT_CALENDAR_STATUS,
    MUHURAT_TRADING_DATE,
    WEEKDAY_HOLIDAYS,
    WEEKEND_HOLIDAYS,
    load_2026_market_calendar,
)

INDIA = ZoneInfo("Asia/Kolkata")


def _insert_bucket_samples(
    database_path,
    bucket_start,
    *,
    count=900,
    injected_offsets=(),
    flagged_offsets=(),
    injected_cpu_delta=0.0,
):
    injected_offsets = set(injected_offsets)
    rows = []
    for index in range(count):
        timestamp = bucket_start + timedelta(seconds=index)
        injected = index in injected_offsets
        context = {
            "timezone": "Asia/Kolkata",
            "session_phase": "opening",
            "workload_profile": "weekday_market_session",
            "anomaly_injected": injected,
        }
        rows.append(
            (
                timestamp.isoformat(),
                "NSE_SIM",
                50.0 + index % 3 + (injected_cpu_delta if injected else 0),
                60.0 + index % 2,
                1000 + index % 5,
                json.dumps(context),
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
        for offset in flagged_offsets:
            connection.execute(
                """
                INSERT INTO anomaly_observations (
                    timestamp_utc, workload_context_key, actual_cpu_pct,
                    expected_cpu_pct, residual_pct, dynamic_threshold_pct,
                    anomaly_score, severity, explanation
                ) VALUES (?, 'weekday_market_session', 99, 50, 49, 2, 20,
                          'high', 'diagnostic flag only')
                """,
                ((bucket_start + timedelta(seconds=offset)).isoformat(),),
            )


def _make_summary(
    local_day: date,
    *,
    cpu_median: float = 50.0,
    is_complete: bool = True,
    is_contaminated: bool = False,
    is_trading_day: bool = True,
) -> BucketSummary:
    local_start = datetime.combine(local_day, datetime.strptime("09:15", "%H:%M").time(), tzinfo=INDIA)
    start_utc = local_start.astimezone(timezone.utc)
    identity = BucketIdentity(
        trading_date=local_day.isoformat(),
        session_phase="opening",
        slot_start_local="09:15",
        bucket_start_utc=start_utc,
        bucket_end_utc=start_utc + timedelta(minutes=15),
    )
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
        cpu_mean_pct=cpu_median,
        cpu_median_pct=cpu_median,
        cpu_max_pct=cpu_median,
        cpu_mad_pct=0.0,
        ram_mean_pct=60.0,
        throughput_mean_tps=1000.0,
        is_complete=is_complete,
        is_contaminated=is_contaminated,
        is_trading_day=is_trading_day,
        eligible_for_baseline=is_complete and is_trading_day and not is_contaminated,
        aggregated_at_utc="2026-11-03T00:00:00+00:00",
    )


def _weekday_dates_before(target: date, count: int) -> list[date]:
    days = []
    current = target - timedelta(days=1)
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current -= timedelta(days=1)
    return days


def _prepare_baseline_database(
    database_path,
    *,
    usable_count: int,
    invalid_recent: int = 0,
    calendar_count: int = 28,
):
    initialize_database(database_path)
    target_day = date(2026, 11, 2)
    record_market_calendar_day(
        database_path, target_day, is_trading_day=True, source="test-calendar"
    )
    candidate_days = _weekday_dates_before(target_day, calendar_count)
    for index, candidate_day in enumerate(candidate_days):
        record_market_calendar_day(
            database_path,
            candidate_day,
            is_trading_day=True,
            source="test-calendar",
        )
        valid = invalid_recent <= index < invalid_recent + usable_count
        summary = _make_summary(
            candidate_day,
            cpu_median=40.0 + index,
            is_complete=valid,
            is_contaminated=not valid,
        )
        persist_bucket_summary(database_path, summary)
    target = _make_summary(target_day, cpu_median=55.0)
    return target, candidate_days


def test_session_classifier_maps_exact_phase_and_slot_boundaries() -> None:
    cases = (
        (datetime(2026, 10, 26, 9, 15, tzinfo=INDIA), "opening", "09:15"),
        (datetime(2026, 10, 26, 9, 59, 59, tzinfo=INDIA), "opening", "09:45"),
        (
            datetime(2026, 10, 26, 10, 0, tzinfo=INDIA),
            "active_trading",
            "10:00",
        ),
        (
            datetime(2026, 10, 26, 14, 29, 59, tzinfo=INDIA),
            "active_trading",
            "14:15",
        ),
        (datetime(2026, 10, 26, 14, 30, tzinfo=INDIA), "closing", "14:30"),
        (datetime(2026, 10, 26, 15, 29, 59, tzinfo=INDIA), "closing", "15:15"),
    )
    for timestamp, expected_phase, expected_slot in cases:
        identity = classify_session_bucket(timestamp)
        assert identity is not None
        assert identity.session_phase == expected_phase
        assert identity.slot_start_local == expected_slot
        assert identity.bucket_end_utc - identity.bucket_start_utc == timedelta(
            minutes=15
        )


def test_off_session_weekend_and_naive_timestamp_classification() -> None:
    assert classify_session_bucket(datetime(2026, 10, 26, 9, 14, tzinfo=INDIA)) is None
    assert classify_session_bucket(datetime(2026, 10, 31, 9, 15, tzinfo=INDIA)) is None
    with pytest.raises(ValueError, match="timezone-aware"):
        classify_session_bucket(datetime(2026, 10, 26, 9, 15))


def test_market_calendar_csv_import_is_explicit_and_idempotent(tmp_path) -> None:
    database_path = tmp_path / "calendar-import.db"
    initialize_database(database_path)
    calendar_path = tmp_path / "market-calendar.csv"
    calendar_path.write_text(
        "local_date,is_trading_day,calendar_source\n"
        "2026-10-26,true,exchange-calendar\n"
        "2026-10-27,false,exchange-calendar\n",
        encoding="utf-8",
    )

    assert load_market_calendar_csv(database_path, calendar_path) == 2
    assert load_market_calendar_csv(database_path, calendar_path) == 2
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT local_date, is_trading_day, calendar_source
            FROM market_calendar_dates ORDER BY local_date
            """
        ).fetchall()
    assert rows == [
        ("2026-10-26", 1, "exchange-calendar"),
        ("2026-10-27", 0, "exchange-calendar"),
    ]


def test_market_calendar_csv_rejects_missing_or_invalid_fields(tmp_path) -> None:
    database_path = tmp_path / "bad-calendar.db"
    initialize_database(database_path)
    calendar_path = tmp_path / "bad-calendar.csv"
    calendar_path.write_text(
        "local_date,is_trading_day\n2026-10-26,true\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="must contain"):
        load_market_calendar_csv(database_path, calendar_path)
    calendar_path.write_text(
        "local_date,is_trading_day,calendar_source\n"
        "2026-10-26,maybe,test\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="line 2"):
        load_market_calendar_csv(database_path, calendar_path)


def test_2026_calendar_records_weekday_weekend_and_pending_special_dates(
    tmp_path,
) -> None:
    database_path = tmp_path / "market-calendar-2026.db"
    initialize_database(database_path)

    assert load_2026_market_calendar(database_path) == 365
    assert load_2026_market_calendar(database_path) == 365
    with sqlite3.connect(database_path) as connection:
        rows = {
            row[0]: (row[1], row[2])
            for row in connection.execute(
                """
                SELECT local_date, is_trading_day, calendar_source
                FROM market_calendar_dates
                """
            )
        }

    assert len(rows) == 365
    assert len(WEEKDAY_HOLIDAYS) == 16
    assert len(WEEKEND_HOLIDAYS) == 4
    assert set(WEEKDAY_HOLIDAYS) == {
        date(2026, 1, 15),
        date(2026, 1, 26),
        date(2026, 3, 3),
        date(2026, 3, 26),
        date(2026, 3, 31),
        date(2026, 4, 3),
        date(2026, 4, 14),
        date(2026, 5, 1),
        date(2026, 5, 28),
        date(2026, 6, 26),
        date(2026, 9, 14),
        date(2026, 10, 2),
        date(2026, 10, 20),
        date(2026, 11, 10),
        date(2026, 11, 24),
        date(2026, 12, 25),
    }
    assert set(WEEKEND_HOLIDAYS) == {
        date(2026, 2, 15),
        date(2026, 3, 21),
        date(2026, 8, 15),
        date(2026, 11, 8),
    }
    for holiday, name in WEEKDAY_HOLIDAYS.items():
        is_trading_day, source = rows[holiday.isoformat()]
        assert is_trading_day == 0
        assert name in source
    for holiday, name in WEEKEND_HOLIDAYS.items():
        is_trading_day, source = rows[holiday.isoformat()]
        assert is_trading_day == 0
        assert name in source

    special_trading_day, special_source = rows[MUHURAT_TRADING_DATE.isoformat()]
    assert special_trading_day == 0
    assert MUHURAT_CALENDAR_STATUS in special_source
    assert rows["2026-11-09"][0] == 1
    with pytest.raises(ValueError, match="session timings"):
        record_market_calendar_day(
            database_path,
            MUHURAT_TRADING_DATE,
            is_trading_day=True,
            source="unverified override",
        )


def test_normal_trading_day_has_25_non_overlapping_session_buckets() -> None:
    starts = trading_bucket_starts(date(2026, 11, 9))
    identities = [classify_session_bucket(start) for start in starts]

    assert len(starts) == 25
    assert [
        sum(identity is not None and identity.session_phase == phase for identity in identities)
        for phase in ("opening", "active_trading", "closing")
    ] == [3, 18, 4]
    assert all(
        later - earlier == timedelta(minutes=15)
        for earlier, later in zip(starts, starts[1:])
    )
    assert starts[2] + timedelta(minutes=15) == starts[3]
    assert starts[20] + timedelta(minutes=15) == starts[21]
    assert classify_session_bucket(
        datetime(2026, 11, 9, 10, 0, tzinfo=INDIA)
    ).session_phase == "active_trading"
    assert classify_session_bucket(
        datetime(2026, 11, 9, 14, 30, tzinfo=INDIA)
    ).session_phase == "closing"
    assert trading_bucket_starts(date(2026, 11, 7)) == ()
    assert trading_bucket_starts(date(2026, 11, 8)) == ()


def test_calendar_holiday_generates_no_regular_bucket_and_baseline_excludes_it(
    tmp_path,
) -> None:
    database_path = tmp_path / "holiday-exclusion.db"
    initialize_database(database_path)
    load_2026_market_calendar(database_path)

    holiday_start = datetime(2026, 11, 10, 9, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    _insert_bucket_samples(database_path, holiday_start)
    assert (
        process_completed_bucket_windows(
            database_path, now=holiday_start + timedelta(minutes=15)
        )
        == 0
    )

    target_day = date(2026, 11, 25)
    target = _make_summary(target_day)
    candidate_day = target_day - timedelta(days=1)
    recorded = 0
    while recorded < 10:
        if candidate_day.weekday() < 5:
            is_trading_day = candidate_day not in WEEKDAY_HOLIDAYS
            summary = _make_summary(
                candidate_day,
                cpu_median=40.0 + recorded,
                is_trading_day=is_trading_day,
            )
            persist_bucket_summary(database_path, summary)
            recorded += 1
        candidate_day -= timedelta(days=1)

    baseline = build_historical_cpu_baseline(database_path, target)

    assert baseline.readiness_state == "BASELINE_READY"
    assert "2026-11-24" not in {
        start[:10] for start in baseline.selected_bucket_starts_utc
    }


def test_pending_special_session_remains_excluded_if_calendar_row_is_misconfigured(
    tmp_path,
) -> None:
    database_path = tmp_path / "pending-special-session.db"
    initialize_database(database_path)
    load_2026_market_calendar(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE market_calendar_dates SET is_trading_day = 1
            WHERE local_date = ?
            """,
            (MUHURAT_TRADING_DATE.isoformat(),),
        )

    special_start = datetime(2026, 11, 8, 9, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    _insert_bucket_samples(database_path, special_start)
    assert (
        process_completed_bucket_windows(
            database_path, now=special_start + timedelta(minutes=15)
        )
        == 0
    )
    pending_baseline = build_historical_cpu_baseline(
        database_path, _make_summary(MUHURAT_TRADING_DATE)
    )
    assert pending_baseline.readiness_state == "INSUFFICIENT_DATA"
    assert pending_baseline.selected_bucket_count == 0


def test_weekend_cannot_be_enabled_for_scheduling_or_baseline_learning(
    tmp_path,
) -> None:
    database_path = tmp_path / "weekend-exclusion.db"
    initialize_database(database_path)
    load_2026_market_calendar(database_path)
    weekend = date(2026, 11, 7)
    with pytest.raises(ValueError, match="Saturday and Sunday"):
        record_market_calendar_day(
            database_path,
            weekend,
            is_trading_day=True,
            source="invalid override",
        )
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE market_calendar_dates SET is_trading_day = 1
            WHERE local_date = ?
            """,
            (weekend.isoformat(),),
        )

    weekend_start = datetime(2026, 11, 7, 9, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    _insert_bucket_samples(database_path, weekend_start)
    assert (
        process_completed_bucket_windows(
            database_path, now=weekend_start + timedelta(minutes=15)
        )
        == 0
    )
    persist_bucket_summary(
        database_path, _make_summary(weekend, is_trading_day=True)
    )
    baseline = build_historical_cpu_baseline(
        database_path, _make_summary(date(2026, 11, 9))
    )
    assert weekend.isoformat() not in {
        start[:10] for start in baseline.selected_bucket_starts_utc
    }


def test_aggregation_validates_coverage_and_never_uses_per_second_flags(
    tmp_path,
) -> None:
    database_path = tmp_path / "bucket.db"
    initialize_database(database_path)
    local_day = date(2026, 10, 26)
    record_market_calendar_day(
        database_path, local_day, is_trading_day=True, source="test-calendar"
    )
    bucket_start = datetime(2026, 10, 26, 9, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    _insert_bucket_samples(
        database_path,
        bucket_start,
        flagged_offsets=(5, 6, 7),
    )

    summary = aggregate_15m_bucket(
        database_path,
        bucket_start,
        as_of_utc=bucket_start + timedelta(minutes=15),
    )

    assert summary.identity.session_phase == "opening"
    assert summary.identity.slot_start_local == "09:15"
    assert summary.sample_count == 900
    assert summary.unique_second_count == 900
    assert summary.coverage_pct == 100
    assert summary.cpu_median_pct == 51.0
    assert summary.is_complete is True
    assert summary.is_contaminated is False
    assert summary.eligible_for_baseline is True
    assert summary.injected_sample_count == 0


def test_injected_missing_and_holiday_buckets_are_not_baseline_eligible(
    tmp_path,
) -> None:
    database_path = tmp_path / "eligibility.db"
    initialize_database(database_path)
    local_day = date(2026, 10, 26)
    record_market_calendar_day(
        database_path, local_day, is_trading_day=False, source="test-holiday"
    )
    bucket_start = datetime(2026, 10, 26, 9, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    _insert_bucket_samples(
        database_path, bucket_start, count=800, injected_offsets=(1,)
    )

    summary = aggregate_15m_bucket(
        database_path,
        bucket_start,
        as_of_utc=bucket_start + timedelta(minutes=15),
    )

    assert summary.coverage_pct < 90
    assert summary.is_complete is False
    assert summary.is_contaminated is True
    assert summary.is_trading_day is False
    assert summary.eligible_for_baseline is False


def test_aggregation_rejects_uncompleted_or_non_boundary_buckets(tmp_path) -> None:
    database_path = tmp_path / "completion.db"
    initialize_database(database_path)
    bucket_start = datetime(2026, 10, 26, 9, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    with pytest.raises(ValueError, match="completed"):
        aggregate_15m_bucket(
            database_path,
            bucket_start,
            as_of_utc=bucket_start + timedelta(minutes=14),
        )
    with pytest.raises(ValueError, match="15-minute boundary"):
        aggregate_15m_bucket(
            database_path,
            bucket_start + timedelta(seconds=1),
            as_of_utc=bucket_start + timedelta(minutes=15),
        )


def test_aggregation_rejects_records_from_a_different_database_origin(
    tmp_path,
) -> None:
    database_path = tmp_path / "simulation.db"
    initialize_simulation_database(database_path, simulation_speed=60)
    local_day = date(2026, 10, 26)
    record_market_calendar_day(
        database_path, local_day, is_trading_day=True, source="test-calendar"
    )
    bucket_start = datetime(2026, 10, 26, 9, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, 'NSE_SIM', 50, 60, 1000, ?)
            """,
            (
                bucket_start.isoformat(),
                json.dumps(
                    {
                        "session_phase": "opening",
                        "data_origin": "live",
                    }
                ),
            ),
        )

    summary = aggregate_15m_bucket(
        database_path,
        bucket_start,
        as_of_utc=bucket_start + timedelta(minutes=15),
    )

    assert summary.data_origin == "accelerated_simulation"
    assert summary.invalid_count == 1
    assert summary.coverage_pct == 0
    assert summary.eligible_for_baseline is False


@pytest.mark.parametrize(
    ("valid_count", "expected_state"),
    (
        (0, "INSUFFICIENT_DATA"),
        (2, "INSUFFICIENT_DATA"),
        (3, "WARMING_UP"),
        (6, "WARMING_UP"),
        (7, "BASELINE_READY"),
    ),
)
def test_historical_baseline_readiness_thresholds(
    tmp_path, valid_count, expected_state
) -> None:
    database_path = tmp_path / f"baseline-{valid_count}.db"
    target, _ = _prepare_baseline_database(
        database_path, usable_count=valid_count
    )

    baseline = build_historical_cpu_baseline(
        database_path,
        target,
        computed_at_utc=datetime(2026, 11, 3, tzinfo=timezone.utc),
    )

    assert baseline.readiness_state == expected_state
    assert baseline.selected_bucket_count == valid_count
    if expected_state == "BASELINE_READY":
        assert baseline.cpu_median_pct is not None
        assert baseline.cpu_mad_pct is not None


def test_baseline_expands_search_and_excludes_invalid_and_confirmed_buckets(
    tmp_path,
) -> None:
    database_path = tmp_path / "expanded-baseline.db"
    target, candidate_days = _prepare_baseline_database(
        database_path, usable_count=8, invalid_recent=3
    )
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE telemetry_buckets_15m
            SET confirmed_anomalous = 1
            WHERE trading_date = ?
            """,
            (candidate_days[3].isoformat(),),
        )

    baseline = build_historical_cpu_baseline(database_path, target)

    assert baseline.readiness_state == "BASELINE_READY"
    assert baseline.candidate_trading_days_searched == 14
    assert baseline.selected_bucket_count == 7
    assert len(baseline.selected_bucket_starts_utc) == 7
    assert candidate_days[0].isoformat() not in {
        start[:10] for start in baseline.selected_bucket_starts_utc
    }


def test_baseline_expands_to_28_trading_days_when_14_are_insufficient(
    tmp_path,
) -> None:
    database_path = tmp_path / "maximum-baseline-search.db"
    target, _ = _prepare_baseline_database(
        database_path,
        usable_count=7,
        invalid_recent=14,
    )

    baseline = build_historical_cpu_baseline(database_path, target)

    assert baseline.readiness_state == "BASELINE_READY"
    assert baseline.candidate_trading_days_searched == 28
    assert baseline.selected_bucket_count == 7


def test_missing_calendar_entry_fails_closed_and_baseline_snapshot_is_idempotent(
    tmp_path,
) -> None:
    database_path = tmp_path / "calendar-required.db"
    initialize_database(database_path)
    target_day = date(2026, 11, 2)
    target = _make_summary(target_day)
    baseline = build_historical_cpu_baseline(database_path, target)
    assert baseline.readiness_state == "INSUFFICIENT_DATA"
    assert baseline.selected_bucket_count == 0

    persist_historical_cpu_baseline(database_path, baseline)
    persist_historical_cpu_baseline(database_path, baseline)
    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT readiness_state, selected_bucket_count
            FROM cpu_bucket_baselines_15m
            """
        ).fetchone()
    assert row == ("INSUFFICIENT_DATA", 0)


def test_bucket_persistence_preserves_confirmation_across_reaggregation(
    tmp_path,
) -> None:
    database_path = tmp_path / "confirmed-bucket.db"
    initialize_database(database_path)
    summary = _make_summary(date(2026, 10, 26))
    persist_bucket_summary(database_path, summary)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            UPDATE telemetry_buckets_15m SET confirmed_anomalous = 1
            WHERE data_origin = ? AND bucket_start_utc = ?
            """,
            (
                summary.data_origin,
                summary.identity.bucket_start_utc.isoformat(),
            ),
        )

    persist_bucket_summary(database_path, summary)

    with sqlite3.connect(database_path) as connection:
        confirmed = connection.execute(
            "SELECT confirmed_anomalous FROM telemetry_buckets_15m"
        ).fetchone()[0]
    assert confirmed == 1


def test_completed_bucket_processing_is_idempotent_and_recovers_missing_baseline(
    tmp_path,
) -> None:
    database_path = tmp_path / "scheduler-recovery.db"
    initialize_database(database_path)
    trading_day = date(2026, 10, 26)
    record_market_calendar_day(
        database_path, trading_day, is_trading_day=True, source="test-calendar"
    )
    bucket_start = datetime(2026, 10, 26, 9, 15, tzinfo=INDIA).astimezone(
        timezone.utc
    )
    _insert_bucket_samples(
        database_path,
        bucket_start,
        flagged_offsets=(10, 11, 12, 13, 14),
    )
    bucket_end = bucket_start + timedelta(minutes=15)

    assert (
        process_completed_bucket_windows(
            database_path, now=bucket_end - timedelta(seconds=1)
        )
        == 0
    )
    assert process_completed_bucket_windows(database_path, now=bucket_end) == 1
    assert process_completed_bucket_windows(database_path, now=bucket_end) == 0

    with sqlite3.connect(database_path) as connection:
        result = connection.execute(
            """
            SELECT bucket.is_complete, bucket.is_contaminated,
                   baseline.readiness_state,
                   baseline.selected_bucket_count
            FROM telemetry_buckets_15m AS bucket
            JOIN cpu_bucket_baselines_15m AS baseline
              ON baseline.data_origin = bucket.data_origin
             AND baseline.target_bucket_start_utc = bucket.bucket_start_utc
            """
        ).fetchone()
        decision = connection.execute(
            """
            SELECT readiness_state, status, scoring_version, score_threshold
            FROM official_bucket_decisions_15m
            """
        ).fetchone()
        connection.execute("DELETE FROM cpu_bucket_baselines_15m")

    assert result == (1, 0, "INSUFFICIENT_DATA", 0)
    assert decision is not None
    assert decision[:2] == ("INSUFFICIENT_DATA", "INSUFFICIENT_DATA")
    assert decision[2].startswith("cpu-median-mad-v1")
    assert decision[3] == 6.0
    assert process_completed_bucket_windows(database_path, now=bucket_end) == 1

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM telemetry_buckets_15m"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM cpu_bucket_baselines_15m"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM official_bucket_decisions_15m"
        ).fetchone()[0] == 1


def test_injected_complete_target_is_scored_but_not_learned(tmp_path) -> None:
    database_path = tmp_path / "injected-official-decision.db"
    target, _ = _prepare_baseline_database(
        database_path, usable_count=7, calendar_count=28
    )
    target_start = target.identity.bucket_start_utc
    _insert_bucket_samples(
        database_path,
        target_start,
        injected_offsets=range(900),
        injected_cpu_delta=30.0,
    )
    bucket_end = target_start + timedelta(minutes=15)

    assert process_completed_bucket_windows(database_path, now=bucket_end) == 1
    with sqlite3.connect(database_path) as connection:
        decision = connection.execute(
            """
            SELECT bucket.is_contaminated, baseline.readiness_state,
                   baseline.selected_bucket_count, decision.status,
                   decision.target_cpu_median_pct,
                   baseline.selected_bucket_starts_json
            FROM telemetry_buckets_15m AS bucket
            JOIN cpu_bucket_baselines_15m AS baseline
              ON baseline.data_origin = bucket.data_origin
             AND baseline.target_bucket_start_utc = bucket.bucket_start_utc
            JOIN official_bucket_decisions_15m AS decision
              ON decision.data_origin = bucket.data_origin
             AND decision.bucket_start_utc = bucket.bucket_start_utc
            """
        ).fetchone()

    assert decision is not None
    contaminated, readiness, count, status, target_median, history_json = decision
    assert contaminated == 1
    assert readiness == "BASELINE_READY"
    assert count == 7
    assert status == "ANOMALOUS"
    assert target_median >= 80
    assert target.identity.bucket_start_utc.isoformat() not in json.loads(
        history_json
    )
