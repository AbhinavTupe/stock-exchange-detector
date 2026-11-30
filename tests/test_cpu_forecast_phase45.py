from collections import deque

import pytest

from telemetry.cpu_forecast_phase45 import (
    CompositeResidualCpuForecastCandidate,
    admit_residual,
    calibrate_composite_threshold,
    composite_positive_residual_score,
)


def test_composite_score_includes_current_residual_in_five_value_window() -> None:
    score = composite_positive_residual_score(10.0, [0.0, 0.0, 0.0, 0.0])

    assert score == 10.0
    assert composite_positive_residual_score(
        1.0, [2.0, 4.0, 6.0, 8.0]
    ) == 4.0


def test_score_uses_only_latest_causal_history_and_handles_warmup() -> None:
    assert composite_positive_residual_score(6.0, [1.0, 2.0]) == 6.0
    assert composite_positive_residual_score(
        1.0, [100.0, 0.0, 0.0, 0.0, 0.0]
    ) == 1.0
    assert composite_positive_residual_score(3.0, [-4.0, 0.0]) == 3.0


def test_history_admission_excludes_suspected_flagged_and_injected_rows() -> None:
    history = deque([1.0], maxlen=4)

    assert not admit_residual(
        history, 9.0, suspected=True, flagged=False, injected=False
    )
    assert not admit_residual(
        history, 9.0, suspected=False, flagged=True, injected=False
    )
    assert not admit_residual(
        history, 9.0, suspected=False, flagged=False, injected=True
    )
    assert list(history) == [1.0]
    assert admit_residual(
        history, 2.0, suspected=False, flagged=False, injected=False
    )
    assert list(history) == [1.0, 2.0]


def test_history_is_not_reset_at_session_boundaries() -> None:
    history = deque([1.0, 2.0, 3.0, 4.0], maxlen=4)
    before_boundary = list(history)

    assert before_boundary == [1.0, 2.0, 3.0, 4.0]
    assert composite_positive_residual_score(5.0, history) == 5.0
    assert list(history) == before_boundary


def test_one_sample_and_sustained_injections_are_scored_without_admission() -> None:
    candidate = CompositeResidualCpuForecastCandidate()
    candidate.calibrate([0.0, 1.0, 2.0, 3.0])
    history = deque([0.0, 0.0, 0.0, 0.0], maxlen=4)

    one_sample_score = candidate.score(5.0, history)
    one_sample_flag = candidate.is_anomaly(one_sample_score)
    assert one_sample_flag
    assert not admit_residual(
        history,
        5.0,
        suspected=False,
        flagged=one_sample_flag,
        injected=True,
    )
    assert list(history) == [0.0, 0.0, 0.0, 0.0]

    sustained_flags = []
    for _ in range(3):
        score = candidate.score(4.0, history)
        flagged = candidate.is_anomaly(score)
        sustained_flags.append(flagged)
        assert not admit_residual(
            history,
            4.0,
            suspected=False,
            flagged=flagged,
            injected=True,
        )

    assert sustained_flags == [True, True, True]
    assert list(history) == [0.0, 0.0, 0.0, 0.0]


def test_threshold_calibration_requires_clean_scores_and_candidate_calibration() -> None:
    assert calibrate_composite_threshold([1.0, 2.0, 3.0]) == 3.0
    candidate = CompositeResidualCpuForecastCandidate()
    with pytest.raises(RuntimeError, match="calibrated"):
        candidate.is_anomaly(1.0)
    candidate.calibrate([1.0, 2.0, 3.0])
    assert candidate.threshold == 3.0
    assert not candidate.is_anomaly(3.0)
    assert candidate.is_anomaly(3.01)


def test_invalid_residuals_and_window_sizes_are_rejected() -> None:
    with pytest.raises(ValueError, match="window size"):
        composite_positive_residual_score(1.0, [], window_size=0)
    with pytest.raises(ValueError, match="finite"):
        composite_positive_residual_score(float("nan"), [])
    with pytest.raises(ValueError, match="finite"):
        calibrate_composite_threshold([float("inf")])
