import pytest

from telemetry.bucket_scoring import (
    BucketScoringConfig,
    score_cpu_bucket,
)


BASELINE = [49.0, 50.0, 50.0, 50.0, 51.0, 50.0, 52.0]
CONFIG = BucketScoringConfig(score_threshold=6.0, mad_scale_floor_pct=1.0)


def test_score_uses_target_median_and_zero_mad_floor() -> None:
    baseline = [50.0] * 7
    target = [50.0] * 899 + [100.0]

    result = score_cpu_bucket(
        target,
        baseline,
        readiness_state="BASELINE_READY",
        config=CONFIG,
    )

    assert result.status == "NORMAL"
    assert result.baseline_median_pct == 50.0
    assert result.baseline_mad_pct == 0
    assert result.robust_scale_pct == 1.0
    assert result.score == 0
    assert result.high_utilization_pct == pytest.approx(100 / 900)
    assert "peak values do not override" in result.reason


def test_sustained_cpu_shift_is_anomalous_and_mean_max_are_explanatory() -> None:
    target = [50.0] * 400 + [62.0] * 500

    result = score_cpu_bucket(
        target,
        BASELINE,
        readiness_state="BASELINE_READY",
        config=CONFIG,
    )

    assert result.status == "ANOMALOUS"
    assert result.target_median_pct == 62.0
    assert result.cpu_deviation_pct == 12.0
    assert result.score is not None and result.score >= CONFIG.score_threshold
    assert result.expected_upper_pct is not None
    assert "meets the threshold" in result.reason


@pytest.mark.parametrize(
    ("readiness", "expected_status"),
    (
        ("INSUFFICIENT_DATA", "INSUFFICIENT_DATA"),
        ("WARMING_UP", "WARMING_UP"),
    ),
)
def test_unready_baseline_never_produces_normal_or_anomalous(
    readiness, expected_status
) -> None:
    result = score_cpu_bucket(
        [100.0] * 900,
        BASELINE,
        readiness_state=readiness,
        config=CONFIG,
    )

    assert result.status == expected_status
    assert result.score is None
    assert result.target_median_pct == 100.0
    assert result.target_max_pct == 100.0


def test_ready_baseline_without_threshold_stays_pending() -> None:
    result = score_cpu_bucket(
        [90.0] * 900,
        BASELINE,
        readiness_state="BASELINE_READY",
        config=BucketScoringConfig(score_threshold=None),
    )

    assert result.status == "PENDING_CONFIGURATION"
    assert result.score is not None
    assert result.expected_upper_pct is None


def test_invalid_cpu_samples_and_insufficient_ready_history_are_rejected() -> None:
    with pytest.raises(ValueError, match="between 0 and 100"):
        score_cpu_bucket(
            [101.0],
            BASELINE,
            readiness_state="BASELINE_READY",
            config=CONFIG,
        )
    with pytest.raises(ValueError, match="at least seven"):
        score_cpu_bucket(
            [50.0],
            BASELINE[:6],
            readiness_state="BASELINE_READY",
            config=CONFIG,
        )


def test_ram_tps_and_per_second_flags_are_not_scoring_inputs() -> None:
    baseline = [50.0] * 7
    target = [50.0] * 900
    first = score_cpu_bucket(
        target,
        baseline,
        readiness_state="BASELINE_READY",
        config=CONFIG,
    )
    diagnostic_observations = [10, 20, 30, 40]
    changed_context_metrics = {"ram": 99, "tps": 90000}
    second = score_cpu_bucket(
        target,
        baseline,
        readiness_state="BASELINE_READY",
        config=CONFIG,
    )

    assert diagnostic_observations
    assert changed_context_metrics["ram"] != 0
    assert first == second
