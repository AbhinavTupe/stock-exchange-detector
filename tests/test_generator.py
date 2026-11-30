from datetime import datetime, time, timedelta, timezone
import random
import statistics

import pytest

from telemetry.config import parse_market_sessions
from telemetry.detector import build_reference_baselines
from telemetry.generator import (
    CLOSING_ASSUMPTIONS,
    INDIA_TIMEZONE,
    MIDDAY_ASSUMPTIONS,
    OPENING_ASSUMPTIONS,
    OFF_SESSION_ASSUMPTIONS,
    _expected_activity,
    _session_phase,
    generate_sample,
)


SESSIONS = parse_market_sessions("09:15-15:30")
LEGACY_SESSIONS = parse_market_sessions("09:15-11:30,12:30-15:30")


def test_generates_bounded_metrics_and_nse_sim_label() -> None:
    sample = generate_sample(
        datetime(2026, 10, 27, 4, 0, tzinfo=timezone.utc),
        SESSIONS,
        rng=random.Random(1),
    )

    assert sample.source_label == "NSE_SIM"
    assert 0 <= sample.cpu_utilization_pct <= 100
    assert 0 <= sample.ram_utilization_pct <= 100
    assert sample.transaction_throughput_tps >= 0


@pytest.mark.parametrize(
    ("timestamp", "cpu_range", "ram_range", "throughput_range"),
    [
        (
            datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc),
            (0, 100),
            (0, 100),
            (0, 10000),
        ),
        (
            datetime(2026, 10, 27, 1, 0, tzinfo=timezone.utc),
            (0, 100),
            (0, 100),
            (0, 10000),
        ),
        (
            datetime(2026, 10, 31, 4, 30, tzinfo=timezone.utc),
            (0, 100),
            (0, 100),
            (0, 10000),
        ),
    ],
)
def test_metrics_stay_within_workload_profile_ranges(
    timestamp: datetime,
    cpu_range: tuple[int, int],
    ram_range: tuple[int, int],
    throughput_range: tuple[int, int],
) -> None:
    sample = generate_sample(timestamp, SESSIONS, rng=random.Random(2))

    assert cpu_range[0] <= sample.cpu_utilization_pct <= cpu_range[1]
    assert ram_range[0] <= sample.ram_utilization_pct <= ram_range[1]
    assert (
        throughput_range[0]
        <= sample.transaction_throughput_tps
        <= throughput_range[1]
    )


def test_normalizes_timestamp_to_utc_and_classifies_market_session() -> None:
    sample = generate_sample(
        datetime.fromisoformat("2026-10-27T10:00:00+05:30"),
        SESSIONS,
        rng=random.Random(1),
    )

    assert sample.timestamp == datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)
    assert sample.timestamp.utcoffset().total_seconds() == 0
    assert sample.workload_context == {
        "timezone": "Asia/Kolkata",
        "weekday_or_weekend": "weekday",
        "market_state": "open",
        "market_session": "09:15-15:30",
        "session_phase": "midday",
        "workload_profile": "weekday_market_session",
        "anomaly_injected": False,
    }


def test_classifies_weekend_and_off_session_workloads() -> None:
    weekend = generate_sample(
        datetime(2026, 10, 31, 4, 30, tzinfo=timezone.utc), SESSIONS
    )
    weekday_off_session = generate_sample(
        datetime(2026, 10, 27, 1, 0, tzinfo=timezone.utc), SESSIONS
    )

    assert weekend.workload_context["workload_profile"] == "weekend"
    assert weekday_off_session.workload_context["workload_profile"] == (
        "weekday_off_session"
    )


def test_anomaly_injects_configured_cpu_without_changing_label() -> None:
    sample = generate_sample(
        datetime(2026, 10, 27, 4, 0, tzinfo=timezone.utc),
        SESSIONS,
        anomaly=True,
        anomaly_cpu_pct=97.5,
    )

    assert sample.cpu_utilization_pct == 97.5
    assert sample.workload_context["anomaly_injected"] is True
    assert sample.source_label == "NSE_SIM"


def test_requires_timezone_aware_timestamp() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        generate_sample(datetime(2026, 10, 27, 4, 0), SESSIONS)


def test_rejects_out_of_range_anomaly_cpu() -> None:
    with pytest.raises(ValueError, match="between 0 and 100"):
        generate_sample(
            datetime(2026, 10, 27, 4, 0, tzinfo=timezone.utc),
            SESSIONS,
            anomaly=True,
            anomaly_cpu_pct=101,
        )


def test_rejects_invalid_market_session() -> None:
    with pytest.raises(ValueError, match="must end after it starts"):
        parse_market_sessions("15:30-09:15")


@pytest.mark.parametrize(
    ("timestamp", "expected_session"),
    (
        ("2026-10-28T11:30:00+05:30", "09:15-11:30"),
        ("2026-10-28T15:30:00+05:30", "12:30-15:30"),
    ),
)
def test_legacy_split_schedule_preserves_inclusive_session_ends(
    timestamp: str, expected_session: str
) -> None:
    sample = generate_sample(
        datetime.fromisoformat(timestamp),
        LEGACY_SESSIONS,
        rng=random.Random(44),
    )

    assert sample.workload_context["market_state"] == "open"
    assert sample.workload_context["market_session"] == expected_session
    assert sample.workload_context["workload_profile"] == "weekday_market_session"


@pytest.mark.parametrize(
    ("local_timestamp", "expected_phase", "expected_profile"),
    (
        ("2026-10-28T09:14:59+05:30", "weekday_off_session", "weekday_off_session"),
        ("2026-10-28T09:15:00+05:30", "opening", "weekday_market_session"),
        ("2026-10-28T09:59:59+05:30", "opening", "weekday_market_session"),
        ("2026-10-28T10:00:00+05:30", "midday", "weekday_market_session"),
        ("2026-10-28T14:29:59+05:30", "midday", "weekday_market_session"),
        ("2026-10-28T14:30:00+05:30", "closing", "weekday_market_session"),
        ("2026-10-28T15:29:59+05:30", "closing", "weekday_market_session"),
        ("2026-10-28T15:30:00+05:30", "weekday_off_session", "weekday_off_session"),
        ("2026-10-31T10:00:00+05:30", "weekend", "weekend"),
    ),
)
def test_classifies_project_session_boundaries(
    local_timestamp: str, expected_phase: str, expected_profile: str
) -> None:
    sample = generate_sample(
        datetime.fromisoformat(local_timestamp),
        SESSIONS,
        rng=random.Random(44),
    )

    assert sample.workload_context["session_phase"] == expected_phase
    assert sample.workload_context["workload_profile"] == expected_profile
    assert sample.source_label == "NSE_SIM"


def test_generation_is_reproducible_with_same_seed_and_timestamp() -> None:
    timestamp = datetime.fromisoformat("2026-10-28T09:22:30+05:30")

    first = generate_sample(timestamp, SESSIONS, rng=random.Random(84021))
    second = generate_sample(timestamp, SESSIONS, rng=random.Random(84021))

    assert first == second


def test_curves_are_continuous_at_session_and_day_edges() -> None:
    def expected(local_timestamp: str) -> tuple[float, float]:
        local = datetime.fromisoformat(local_timestamp).astimezone(INDIA_TIMEZONE)
        phase = local.time().replace(tzinfo=None)
        session_phase = _session_phase(phase)
        if session_phase == "opening":
            profile = OPENING_ASSUMPTIONS
        elif session_phase == "midday":
            profile = MIDDAY_ASSUMPTIONS
        elif session_phase == "closing":
            profile = CLOSING_ASSUMPTIONS
        else:
            profile = OFF_SESSION_ASSUMPTIONS
        matching = phase >= time(9, 15) and phase < time(15, 30)
        return _expected_activity(phase, session_phase, matching, profile)

    boundaries = (
        ("2026-10-28T09:15:00+05:30", "2026-10-28T09:14:59+05:30"),
        ("2026-10-28T10:00:00+05:30", "2026-10-28T09:59:59+05:30"),
        ("2026-10-28T14:30:00+05:30", "2026-10-28T14:29:59+05:30"),
        ("2026-10-28T15:30:00+05:30", "2026-10-28T15:29:59+05:30"),
    )
    for boundary, before in boundaries:
        before_values = expected(before)
        at_values = expected(boundary)
        assert abs(at_values[0] - before_values[0]) < 0.01
        assert abs(at_values[1] - before_values[1]) < 1


def test_session_workloads_are_distinguishable_across_seeds_and_days() -> None:
    accumulators = {
        name: {"cpu": [], "throughput": [], "ram": []}
        for name in ("opening", "midday", "closing")
    }
    monday = datetime.fromisoformat("2026-10-05T00:00:00+05:30")
    for seed in range(20261030, 20261038):
        rng = random.Random(seed)
        seed_samples = {
            name: {"cpu": [], "throughput": []}
            for name in ("opening", "midday", "closing")
        }
        for day in range(20):
            date = monday + timedelta(days=day)
            if date.weekday() >= 5:
                continue
            for phase, start, end in (
                ("opening", 9 * 60 + 15, 10 * 60),
                ("midday", 10 * 60, 14 * 60 + 30),
                ("closing", 14 * 60 + 30, 15 * 60 + 30),
            ):
                for minute in range(start, end, 5):
                    timestamp = date.replace(
                        hour=minute // 60,
                        minute=minute % 60,
                        second=0,
                    )
                    sample = generate_sample(timestamp, SESSIONS, rng=rng)
                    accumulators[phase]["cpu"].append(
                        sample.cpu_utilization_pct
                    )
                    accumulators[phase]["throughput"].append(
                        sample.transaction_throughput_tps
                    )
                    accumulators[phase]["ram"].append(sample.ram_utilization_pct)
                    seed_samples[phase]["cpu"].append(
                        sample.cpu_utilization_pct
                    )
                    seed_samples[phase]["throughput"].append(
                        sample.transaction_throughput_tps
                    )

        per_seed_cpu_means = {
            phase: statistics.mean(values["cpu"])
            for phase, values in seed_samples.items()
        }
        per_seed_throughput_means = {
            phase: statistics.mean(values["throughput"])
            for phase, values in seed_samples.items()
        }
        assert per_seed_cpu_means["opening"] > per_seed_cpu_means["midday"]
        assert per_seed_cpu_means["closing"] > per_seed_cpu_means["opening"]
        assert (
            per_seed_throughput_means["opening"]
            > per_seed_throughput_means["midday"]
        )
        assert (
            per_seed_throughput_means["closing"]
            > per_seed_throughput_means["opening"]
        )

    cpu_means = {
        phase: statistics.mean(values["cpu"])
        for phase, values in accumulators.items()
    }
    throughput_means = {
        phase: statistics.mean(values["throughput"])
        for phase, values in accumulators.items()
    }
    assert cpu_means["opening"] - cpu_means["midday"] > 8
    assert cpu_means["closing"] - cpu_means["midday"] > 10
    assert cpu_means["closing"] - cpu_means["opening"] > 3
    assert throughput_means["opening"] - throughput_means["midday"] > 500
    assert throughput_means["closing"] - throughput_means["midday"] > 1000
    assert throughput_means["closing"] - throughput_means["opening"] > 300


def test_ram_is_independent_of_cpu_and_metrics_remain_bounded() -> None:
    timestamp = datetime.fromisoformat("2026-10-28T09:22:30+05:30")
    samples = [
        generate_sample(timestamp, SESSIONS, rng=random.Random(seed))
        for seed in range(300)
    ]

    assert all(0 <= sample.cpu_utilization_pct <= 100 for sample in samples)
    assert all(0 <= sample.ram_utilization_pct <= 100 for sample in samples)
    assert all(0 <= sample.transaction_throughput_tps <= 10000 for sample in samples)
    correlation = _correlation(
        [sample.cpu_utilization_pct for sample in samples],
        [sample.ram_utilization_pct for sample in samples],
    )
    assert abs(correlation) < 0.2


def test_clean_reference_generation_is_not_changed_by_injected_sample() -> None:
    reference_timestamp = datetime(2026, 10, 28, 4, 0, tzinfo=timezone.utc)
    before = build_reference_baselines(SESSIONS, end_time=reference_timestamp)
    injected = generate_sample(
        reference_timestamp,
        SESSIONS,
        rng=random.Random(10),
        anomaly=True,
        anomaly_cpu_pct=99,
    )
    after = build_reference_baselines(SESSIONS, end_time=reference_timestamp)

    assert injected.workload_context["anomaly_injected"] is True
    assert injected.cpu_utilization_pct == 99
    assert before == after


def _correlation(left: list[float], right: list[float]) -> float:
    left_mean = statistics.mean(left)
    right_mean = statistics.mean(right)
    covariance = statistics.mean(
        (left_value - left_mean) * (right_value - right_mean)
        for left_value, right_value in zip(left, right, strict=True)
    )
    left_stddev = statistics.pstdev(left)
    right_stddev = statistics.pstdev(right)
    return covariance / (left_stddev * right_stddev)
