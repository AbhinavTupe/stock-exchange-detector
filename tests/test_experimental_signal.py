from collections import deque
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import random

import pytest

from telemetry.candidate_evaluation import VALIDATION_SEEDS
from telemetry.config import parse_market_sessions
from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.experimental_signal import (
    CandidateADetector,
    LOCKED_CUTOFF,
    MINIMUM_RECENT_SAMPLES,
    RECENT_WINDOW_SIZE,
    RECOVERY_SAMPLES,
)
from telemetry.generator import generate_sample

SESSIONS = parse_market_sessions("09:15-11:30,12:30-15:30")
REFERENCE_END = datetime(2026, 11, 2, tzinfo=timezone.utc)
START = datetime(2026, 10, 26, 3, 45, tzinfo=timezone.utc)
MIDDAY_START = datetime(2026, 10, 26, 7, 0, tzinfo=timezone.utc)


def build_candidate() -> CandidateADetector:
    baseline = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    return CandidateADetector(CpuAnomalyDetector(baseline))


def sample_at(index: int, cpu: float, context: str = "weekday_opening"):
    anchors = {
        "weekday_opening": START,
        "weekday_midday": MIDDAY_START,
        "weekday_off_session": datetime(
            2026, 10, 26, 2, 30, tzinfo=timezone.utc
        ),
        "saturday": datetime(2026, 10, 31, 4, 30, tzinfo=timezone.utc),
    }
    sample = generate_sample(
        anchors[context] + timedelta(seconds=index),
        SESSIONS,
        rng=random.Random(index + 700),
    )
    return replace(sample, cpu_utilization_pct=cpu)


def test_candidate_waits_for_both_full_windows() -> None:
    candidate = build_candidate()
    profile = "weekday_market_midday"
    recent = candidate._recent_residuals.setdefault(
        profile, deque(maxlen=RECENT_WINDOW_SIZE)
    )

    assert candidate._score(profile, recent) is None
    for index in range(MINIMUM_RECENT_SAMPLES - 1):
        candidate.evaluate(sample_at(index, 50, context="weekday_midday"))
    assert candidate.last_score(profile) is None
    candidate.evaluate(
        sample_at(
            MINIMUM_RECENT_SAMPLES - 1,
            50,
            context="weekday_midday",
        )
    )
    assert candidate.last_score(profile) is not None


def test_candidate_signal_rejects_cutoff_mismatch_on_restore() -> None:
    candidate = build_candidate()
    state = candidate.export_runtime_state()
    state["cutoff"] = LOCKED_CUTOFF + 0.1

    with pytest.raises(ValueError, match="cutoff"):
        CandidateADetector(
            CpuAnomalyDetector(
                build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
            ),
            cutoff=LOCKED_CUTOFF,
            state=state,
        )


def test_isolated_spike_does_not_dominate_recent_window() -> None:
    candidate = build_candidate()
    for index in range(RECENT_WINDOW_SIZE - 1):
        result = candidate.evaluate(
            sample_at(index, 50, context="weekday_midday")
        )
        assert not result.is_anomaly
    spike_result = candidate.evaluate(
        sample_at(
            RECENT_WINDOW_SIZE - 1,
            99,
            context="weekday_midday",
        )
    )

    assert spike_result.is_anomaly
    assert "Candidate A" not in spike_result.explanation
    assert candidate.last_score("weekday_market_midday") is not None
    assert candidate.last_score("weekday_market_midday") < LOCKED_CUTOFF


def test_candidate_flags_sustained_signal_without_using_injection_label() -> None:
    ordinary = build_candidate()
    labelled = build_candidate()
    outputs = []
    for index in range(RECENT_WINDOW_SIZE + 5):
        timestamp = START + timedelta(seconds=index)
        clean = sample_at(index, 55)
        marked = replace(
            clean,
            workload_context={
                **clean.workload_context,
                "anomaly_injected": True,
            },
        )
        outputs.append(
            (
                ordinary.evaluate(clean),
                labelled.evaluate(marked),
            )
        )

    assert all(left == right for left, right in outputs)


def test_context_transition_resets_candidate_recent_history() -> None:
    candidate = build_candidate()
    for index in range(RECENT_WINDOW_SIZE):
        candidate.evaluate(sample_at(index, 55))

    candidate.evaluate(
        sample_at(0, 20, context="weekday_off_session")
    )

    assert len(candidate._recent_residuals["weekday_off_session"]) == 1
    assert candidate.last_score("weekday_off_session") is None


def test_candidate_state_round_trip_preserves_score_and_recovery() -> None:
    original = build_candidate()
    for index in range(RECENT_WINDOW_SIZE + 5):
        original.evaluate(sample_at(index, 55))
    state = original.export_runtime_state()
    restored = CandidateADetector.restore(
        CpuAnomalyDetector(
            build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
        ),
        state,
    )
    next_sample = sample_at(RECENT_WINDOW_SIZE + 5, 50)

    expected = original.evaluate(next_sample)
    actual = restored.evaluate(next_sample)

    assert actual == expected
    assert restored.last_score("weekday_market_opening") == (
        original.last_score("weekday_market_opening")
    )


def test_candidate_suppression_prevents_baseline_update() -> None:
    baseline = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    detector = CpuAnomalyDetector(baseline)
    candidate = CandidateADetector(detector)
    profile = "weekday_market_opening"
    original_history = detector.export_state()[profile]

    for index in range(RECENT_WINDOW_SIZE + 5):
        sample = sample_at(index, 75)
        result = candidate.evaluate(sample)
        if result.is_anomaly:
            with pytest.raises(ValueError, match="Candidate-flagged"):
                candidate.update_baseline(sample, result)
            break
    else:
        pytest.fail("The locked Candidate A cutoff did not flag the sustained shift.")

    assert detector.export_state()[profile] == original_history


def test_validation_seeds_are_disjoint_from_development_seeds() -> None:
    assert VALIDATION_SEEDS == (21032, 21033, 21034, 21035, 21036)
    assert not set(VALIDATION_SEEDS).intersection({21027, 21028, 21029})


def test_recovery_state_resets_after_configured_consecutive_samples() -> None:
    candidate = build_candidate()
    profile = "weekday_market_opening"
    candidate._active_contexts.add(profile)
    candidate._recovery_counts[profile] = RECOVERY_SAMPLES - 1
    candidate._last_scores[profile] = 0.0
    for index in range(RECENT_WINDOW_SIZE):
        result = candidate.evaluate(sample_at(index, 50))
    assert not result.is_anomaly
    assert profile not in candidate._active_contexts
