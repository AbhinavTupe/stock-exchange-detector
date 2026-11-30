import random
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone

from telemetry.config import parse_market_sessions
from telemetry.detector import (
    CpuAnomalyDetector,
    REFERENCE_CONTEXTS,
    build_reference_baselines,
    workload_context_key,
)
from telemetry.generator import generate_sample
from telemetry.market_calendar_2026 import (
    load_2026_market_calendar,
    market_calendar_2026_dates,
)
from telemetry.storage import (
    initialize_database,
    load_market_calendar_dates,
    load_detector_runtime_state,
    load_detector_state,
    seed_detector_state,
)

SESSIONS = parse_market_sessions("09:15-15:30")
REFERENCE_END = datetime(2026, 11, 5, 8, 44, 53, tzinfo=timezone.utc)


def _sample_at(utc_timestamp: datetime, cpu: float = 50):
    sample = generate_sample(utc_timestamp, SESSIONS, rng=random.Random(44))
    return replace(sample, cpu_utilization_pct=cpu)


def test_56_day_reference_has_ready_session_specific_contexts() -> None:
    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)

    assert tuple(baselines) == REFERENCE_CONTEXTS
    assert baselines.observation_counts["weekday_market_opening"] == 111
    assert baselines.observation_counts["weekday_market_midday"] == 666
    assert baselines.observation_counts["weekday_market_closing"] == 148
    assert all(
        baselines.readiness[context]
        for context in (
            "weekday_market_opening",
            "weekday_market_midday",
            "weekday_market_closing",
        )
    )
    assert len(baselines["weekday_market_midday"]) == 512
    assert baselines.observation_counts["weekday_market_midday"] > len(
        baselines["weekday_market_midday"]
    )


def test_session_boundaries_select_distinct_baselines() -> None:
    samples = (
        (
            datetime(2026, 10, 27, 3, 44, 59, tzinfo=timezone.utc),
            "weekday_off_session",
        ),
        (
            datetime(2026, 10, 27, 3, 45, 0, tzinfo=timezone.utc),
            "weekday_market_opening",
        ),
        (
            datetime(2026, 10, 27, 4, 30, 0, tzinfo=timezone.utc),
            "weekday_market_midday",
        ),
        (
            datetime(2026, 10, 27, 9, 0, 0, tzinfo=timezone.utc),
            "weekday_market_closing",
        ),
        (
            datetime(2026, 10, 27, 10, 0, 0, tzinfo=timezone.utc),
            "weekday_off_session",
        ),
        (
            datetime(2026, 10, 31, 4, 30, 0, tzinfo=timezone.utc),
            "weekend",
        ),
    )

    for timestamp, expected_context in samples:
        sample = generate_sample(timestamp, SESSIONS)
        assert workload_context_key(sample.workload_context) == expected_context


def test_missing_calendar_coverage_blocks_readiness_and_runtime_learning(
    tmp_path,
) -> None:
    calendar = market_calendar_2026_dates()
    missing_date = datetime(2026, 10, 20).date()
    del calendar[missing_date]
    baselines = build_reference_baselines(
        SESSIONS,
        end_time=REFERENCE_END,
        calendar_dates=calendar,
    )

    assert not baselines.readiness["weekday_market_midday"]
    assert "calendar coverage is missing" in baselines.readiness_reasons[
        "weekday_market_midday"
    ]

    database_path = tmp_path / "calendar-gap.db"
    initialize_database(database_path)
    seed_detector_state(database_path, baselines)
    restored = CpuAnomalyDetector(load_detector_state(database_path))
    before = restored.export_state()["weekday_market_midday"]
    sample = _sample_at(datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc))
    result = restored.evaluate(sample)
    restored.update_baseline(sample, result)

    assert not result.baseline_ready
    assert not result.is_anomaly
    assert "NOT_READY" in result.explanation
    assert restored.export_state()["weekday_market_midday"] == before


def test_incomplete_calendar_table_does_not_assume_unlisted_days_are_trading(
    tmp_path,
) -> None:
    database_path = tmp_path / "missing-calendar.db"
    initialize_database(database_path)
    load_2026_market_calendar(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute("DELETE FROM market_calendar_dates")

    assert load_market_calendar_dates(database_path) == {}
    baselines = build_reference_baselines(
        SESSIONS,
        end_time=REFERENCE_END,
        calendar_dates=load_market_calendar_dates(database_path),
        calendar_source="empty disposable calendar",
    )

    assert all(not ready for ready in baselines.readiness.values())
    assert all(
        "calendar coverage is missing" in reason
        for reason in baselines.readiness_reasons.values()
    )


def test_invalid_and_duplicate_reference_samples_do_not_count(
    monkeypatch,
) -> None:
    from telemetry import detector as detector_module

    original_generate_sample = detector_module.generate_sample
    opening_calls = 0
    first_opening_timestamp = None

    def generate_with_bad_opening_rows(timestamp, market_sessions, *, rng=None):
        nonlocal opening_calls, first_opening_timestamp
        sample = original_generate_sample(timestamp, market_sessions, rng=rng)
        if sample.workload_context["session_phase"] == "opening":
            opening_calls += 1
            if opening_calls == 1:
                first_opening_timestamp = sample.timestamp
                return replace(sample, cpu_utilization_pct=float("nan"))
            if opening_calls == 2:
                return replace(sample, cpu_utilization_pct=101.0)
            if opening_calls == 3:
                return replace(sample, timestamp=first_opening_timestamp)
        return sample

    monkeypatch.setattr(
        detector_module, "generate_sample", generate_with_bad_opening_rows
    )
    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)

    assert baselines.observation_counts["weekday_market_opening"] == 108
    assert len(baselines["weekday_market_opening"]) == 108


def test_baseline_readiness_and_histories_survive_restart(tmp_path) -> None:
    database_path = tmp_path / "ready-restart.db"
    initialize_database(database_path)
    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    seed_detector_state(database_path, baselines)

    (
        baseline,
        residuals,
        configuration,
        quarantine,
        last_evaluations,
        suspect_history,
    ) = load_detector_runtime_state(database_path)
    restarted = CpuAnomalyDetector(
        baseline,
        residual_history=residuals,
        configuration=configuration,
        baseline_quarantine=quarantine,
        last_evaluation_timestamps=last_evaluations,
        suspect_residual_history=suspect_history,
    )

    assert restarted.export_state() == dict(baselines)
    assert len(restarted.export_state()["weekday_market_opening"]) >= 100
    assert len(restarted.export_state()["weekday_market_midday"]) == 512
    assert len(restarted.export_state()["weekday_market_closing"]) >= 100
    assert restarted.evaluate(
        _sample_at(datetime(2026, 10, 27, 3, 45, tzinfo=timezone.utc))
    ).baseline_ready
    with sqlite3.connect(database_path) as connection:
        metadata = dict(
            connection.execute(
                """
                SELECT context_key, reference_ready
                FROM detector_baseline_readiness
                """
            ).fetchall()
        )
    assert all(metadata[context] == 1 for context in REFERENCE_CONTEXTS)


def test_existing_shared_state_and_stored_events_are_not_rewritten(tmp_path) -> None:
    database_path = tmp_path / "legacy-state.db"
    initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO detector_state (
                context_key, cpu_history_json, updated_at_utc
            ) VALUES ('weekday_market_session', '[40.0, 50.0]',
                      '2026-10-27T00:00:00+00:00')
            """
        )
        connection.execute(
            """
            INSERT INTO anomaly_events (
                timestamp_utc, host_label, source_label, actual_cpu_pct,
                expected_cpu_pct, dynamic_threshold_pct, anomaly_score,
                severity, explanation, workload_context_key,
                last_timestamp_utc, sample_count, max_anomaly_score
            ) VALUES ('2026-10-27T00:00:00+00:00', 'host', 'NSE_SIM',
                      95, 50, 20, 2.25, 'high', 'preserve me',
                      'weekday_market_session', '2026-10-27T00:00:00+00:00',
                      1, 2.25)
            """
        )

    baselines = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    seed_detector_state(database_path, baselines)

    with sqlite3.connect(database_path) as connection:
        legacy_history = connection.execute(
            """
            SELECT cpu_history_json FROM detector_state
            WHERE context_key = 'weekday_market_session'
            """
        ).fetchone()[0]
        event = connection.execute(
            """
            SELECT explanation, workload_context_key, sample_count
            FROM anomaly_events
            """
        ).fetchone()

    assert legacy_history == "[40.0, 50.0]"
    assert event == ("preserve me", "weekday_market_session", 1)
