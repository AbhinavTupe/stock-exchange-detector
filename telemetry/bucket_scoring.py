"""Versioned CPU-only scoring for completed 15-minute buckets."""

from dataclasses import dataclass
import math
import os
import statistics
from typing import Literal

OfficialStatus = Literal[
    "NORMAL",
    "ANOMALOUS",
    "INSUFFICIENT_DATA",
    "WARMING_UP",
    "PENDING_CONFIGURATION",
]
MetricName = Literal["cpu", "ram", "tps"]
MetricStatus = Literal[
    "NORMAL",
    "HIGH_ANOMALY",
    "LOW_ANOMALY",
    "INSUFFICIENT_DATA",
    "WARMING_UP",
]

SCORING_VERSION = "cpu-median-mad-v1"
MAD_TO_SIGMA = 1.4826
DEFAULT_MAD_SCALE_FLOOR_PCT = 1.0
DEFAULT_SCORE_THRESHOLD = 6.0
DEFAULT_HIGH_UTILIZATION_LEVEL_PCT = 80.0
METRIC_SCORING_VERSION = "metric-median-mad-v1"


@dataclass(frozen=True)
class BucketScoringConfig:
    score_threshold: float | None = DEFAULT_SCORE_THRESHOLD
    mad_scale_floor_pct: float = DEFAULT_MAD_SCALE_FLOOR_PCT
    high_utilization_level_pct: float = DEFAULT_HIGH_UTILIZATION_LEVEL_PCT
    version: str = SCORING_VERSION

    @property
    def effective_version(self) -> str:
        threshold = (
            "pending"
            if self.score_threshold is None
            else f"{self.score_threshold:g}"
        )
        return (
            f"{self.version}:threshold={threshold}:"
            f"mad_floor={self.mad_scale_floor_pct:g}:"
            f"high_cpu={self.high_utilization_level_pct:g}"
        )


@dataclass(frozen=True)
class BucketScore:
    status: OfficialStatus
    score: float | None
    threshold: float | None
    baseline_median_pct: float | None
    baseline_mad_pct: float | None
    robust_scale_pct: float | None
    cpu_deviation_pct: float | None
    expected_lower_pct: float | None
    expected_upper_pct: float | None
    target_mean_pct: float | None
    target_median_pct: float | None
    target_max_pct: float | None
    high_utilization_pct: float | None
    scoring_version: str
    reason: str


@dataclass(frozen=True)
class MetricScoringConfig:
    metric: MetricName
    score_threshold: float
    mad_scale_floor: float

    @property
    def effective_version(self) -> str:
        return (
            f"{METRIC_SCORING_VERSION}:{self.metric}:"
            f"threshold={self.score_threshold:g}:"
            f"mad_floor={self.mad_scale_floor:g}"
        )


@dataclass(frozen=True)
class MetricBucketScore:
    metric: MetricName
    status: MetricStatus
    score: float | None
    high_score: float | None
    low_score: float | None
    threshold: float
    baseline_median: float | None
    baseline_mad: float | None
    robust_scale: float | None
    target_median: float | None
    expected_lower: float | None
    expected_upper: float | None
    scoring_version: str
    reason: str


DEFAULT_METRIC_CONFIGS: dict[MetricName, MetricScoringConfig] = {
    "cpu": MetricScoringConfig("cpu", score_threshold=6.0, mad_scale_floor=1.0),
    "ram": MetricScoringConfig("ram", score_threshold=6.0, mad_scale_floor=1.0),
    "tps": MetricScoringConfig("tps", score_threshold=5.0, mad_scale_floor=150.0),
}


def metric_scoring_configs_from_environment(
) -> dict[MetricName, MetricScoringConfig]:
    """Load independently tunable configurations for the official bucket detectors."""
    configs: dict[MetricName, MetricScoringConfig] = {}
    for metric, defaults in DEFAULT_METRIC_CONFIGS.items():
        prefix = f"BUCKET_{metric.upper()}"
        raw_threshold = os.getenv(f"{prefix}_SCORE_THRESHOLD")
        threshold = (
            float(raw_threshold)
            if raw_threshold is not None and raw_threshold.strip()
            else defaults.score_threshold
        )
        floor_setting = {
            "cpu": "BUCKET_CPU_MAD_SCALE_FLOOR_PCT",
            "ram": "BUCKET_RAM_MAD_SCALE_FLOOR_PCT",
            "tps": "BUCKET_TPS_MAD_SCALE_FLOOR_TPS",
        }[metric]
        floor = float(
            os.getenv(
                floor_setting,
                str(defaults.mad_scale_floor),
            )
        )
        if not math.isfinite(threshold) or threshold <= 0:
            raise ValueError(f"{prefix}_SCORE_THRESHOLD must be a positive number.")
        if not math.isfinite(floor) or floor <= 0:
            raise ValueError(f"{prefix}_MAD_SCALE_FLOOR must be a positive number.")
        configs[metric] = MetricScoringConfig(metric, threshold, floor)
    return configs


def score_metric_bucket(
    target_values: list[float],
    historical_bucket_values: list[float],
    *,
    readiness_state: str,
    config: MetricScoringConfig,
) -> MetricBucketScore:
    """Apply the shared two-sided median/MAD score to one metric's 15-minute bucket."""
    upper_bound = 100.0 if config.metric in ("cpu", "ram") else None
    target = _finite_metric_values(target_values, upper_bound)
    history = _finite_metric_values(historical_bucket_values, upper_bound)
    version = config.effective_version
    target_median = statistics.median(target) if target else None
    baseline_median = statistics.median(history) if history else None
    baseline_mad = (
        statistics.median(abs(value - baseline_median) for value in history)
        if baseline_median is not None
        else None
    )
    robust_scale = (
        max(MAD_TO_SIGMA * baseline_mad, config.mad_scale_floor)
        if baseline_mad is not None
        else None
    )
    if readiness_state == "INSUFFICIENT_DATA":
        return _metric_empty_result(
            config,
            "INSUFFICIENT_DATA",
            "At most two valid comparable historical buckets are available.",
            baseline_median,
            baseline_mad,
            robust_scale,
            target_median,
        )
    if readiness_state == "WARMING_UP":
        return _metric_empty_result(
            config,
            "WARMING_UP",
            "Fewer than seven valid comparable historical buckets are available.",
            baseline_median,
            baseline_mad,
            robust_scale,
            target_median,
        )
    if readiness_state != "BASELINE_READY" or len(history) < 7:
        raise ValueError("A metric score requires at least seven ready baseline buckets.")
    if not target:
        return _metric_empty_result(
            config,
            "INSUFFICIENT_DATA",
            f"The target {config.metric.upper()} bucket has no valid values.",
            baseline_median,
            baseline_mad,
            robust_scale,
            target_median,
        )

    assert baseline_median is not None
    assert baseline_mad is not None
    assert robust_scale is not None
    assert target_median is not None
    high_score = (target_median - baseline_median) / robust_scale
    low_score = (baseline_median - target_median) / robust_scale
    score = max(high_score, low_score)
    expected_lower = baseline_median - config.score_threshold * robust_scale
    expected_upper = baseline_median + config.score_threshold * robust_scale
    if high_score >= config.score_threshold:
        status: MetricStatus = "HIGH_ANOMALY"
        reason = (
            f"{config.metric.upper()} target median is {target_median - baseline_median:.3f} "
            f"above its historical median; high score {high_score:.3f} meets the "
            f"threshold {config.score_threshold:.3f}."
        )
    elif low_score >= config.score_threshold:
        status = "LOW_ANOMALY"
        reason = (
            f"{config.metric.upper()} target median is {baseline_median - target_median:.3f} "
            f"below its historical median; low score {low_score:.3f} meets the "
            f"threshold {config.score_threshold:.3f}."
        )
    else:
        status = "NORMAL"
        reason = (
            f"{config.metric.upper()} high score {high_score:.3f} and low score "
            f"{low_score:.3f} are both below threshold {config.score_threshold:.3f}."
        )
    if expected_lower < 0:
        expected_lower = 0.0
    if upper_bound is not None:
        expected_upper = min(upper_bound, expected_upper)
    return MetricBucketScore(
        metric=config.metric,
        status=status,
        score=score,
        high_score=high_score,
        low_score=low_score,
        threshold=config.score_threshold,
        baseline_median=baseline_median,
        baseline_mad=baseline_mad,
        robust_scale=robust_scale,
        target_median=target_median,
        expected_lower=expected_lower,
        expected_upper=expected_upper,
        scoring_version=version,
        reason=reason,
    )


def _finite_metric_values(values: list[float], upper_bound: float | None) -> list[float]:
    result = [float(value) for value in values]
    if any(
        not math.isfinite(value) or value < 0
        or (upper_bound is not None and value > upper_bound)
        for value in result
    ):
        description = (
            "finite and non-negative"
            if upper_bound is None
            else f"finite values between 0 and {upper_bound:g}"
        )
        raise ValueError(f"Metric samples must be {description}.")
    return result


def _metric_empty_result(
    config: MetricScoringConfig,
    status: MetricStatus,
    reason: str,
    baseline_median: float | None,
    baseline_mad: float | None,
    robust_scale: float | None,
    target_median: float | None,
) -> MetricBucketScore:
    return MetricBucketScore(
        metric=config.metric,
        status=status,
        score=None,
        high_score=None,
        low_score=None,
        threshold=config.score_threshold,
        baseline_median=baseline_median,
        baseline_mad=baseline_mad,
        robust_scale=robust_scale,
        target_median=target_median,
        expected_lower=None,
        expected_upper=None,
        scoring_version=config.effective_version,
        reason=reason,
    )


def scoring_config_from_environment() -> BucketScoringConfig:
    raw_threshold = os.getenv(
        "BUCKET_CPU_SCORE_THRESHOLD", str(DEFAULT_SCORE_THRESHOLD)
    )
    threshold = None if not raw_threshold.strip() else float(raw_threshold)
    floor = float(
        os.getenv(
            "BUCKET_CPU_MAD_SCALE_FLOOR_PCT",
            str(DEFAULT_MAD_SCALE_FLOOR_PCT),
        )
    )
    high_level = float(
        os.getenv(
            "BUCKET_CPU_HIGH_UTILIZATION_LEVEL_PCT",
            str(DEFAULT_HIGH_UTILIZATION_LEVEL_PCT),
        )
    )
    if threshold is not None and (not math.isfinite(threshold) or threshold <= 0):
        raise ValueError("BUCKET_CPU_SCORE_THRESHOLD must be a positive number.")
    if not math.isfinite(floor) or floor <= 0:
        raise ValueError("BUCKET_CPU_MAD_SCALE_FLOOR_PCT must be positive.")
    if not math.isfinite(high_level) or not 0 < high_level <= 100:
        raise ValueError(
            "BUCKET_CPU_HIGH_UTILIZATION_LEVEL_PCT must be greater than 0 "
            "and at most 100."
        )
    return BucketScoringConfig(
        score_threshold=threshold,
        mad_scale_floor_pct=floor,
        high_utilization_level_pct=high_level,
    )


def _finite_values(values: list[float]) -> list[float]:
    result = [float(value) for value in values]
    if any(not math.isfinite(value) or not 0 <= value <= 100 for value in result):
        raise ValueError("CPU samples must be finite values between 0 and 100.")
    return result


def score_cpu_bucket(
    target_cpu_samples: list[float],
    historical_bucket_medians: list[float],
    *,
    readiness_state: str,
    config: BucketScoringConfig,
) -> BucketScore:
    """Compatibility wrapper around the shared two-sided metric scorer."""
    target = _finite_values(target_cpu_samples)
    history = _finite_values(historical_bucket_medians)
    target_mean = statistics.fmean(target) if target else None
    target_median = statistics.median(target) if target else None
    target_max = max(target) if target else None
    high_pct = (
        sum(value >= config.high_utilization_level_pct for value in target)
        / len(target)
        * 100
        if target
        else None
    )
    scoring_threshold = (
        config.score_threshold
        if config.score_threshold is not None
        else DEFAULT_SCORE_THRESHOLD
    )
    metric_score = score_metric_bucket(
        target,
        history,
        readiness_state=readiness_state,
        config=MetricScoringConfig(
            metric="cpu",
            score_threshold=scoring_threshold,
            mad_scale_floor=config.mad_scale_floor_pct,
        ),
    )
    baseline_median = metric_score.baseline_median
    baseline_mad = metric_score.baseline_mad
    robust_scale = metric_score.robust_scale
    deviation = (
        target_median - baseline_median
        if target_median is not None and baseline_median is not None
        else None
    )
    signed_score = (
        deviation / robust_scale
        if (
            metric_score.score is not None
            and deviation is not None
            and robust_scale is not None
        )
        else None
    )
    status: OfficialStatus = (
        "ANOMALOUS"
        if metric_score.status in ("HIGH_ANOMALY", "LOW_ANOMALY")
        else metric_score.status
    )
    reason = metric_score.reason
    if config.score_threshold is None and metric_score.status in (
        "NORMAL",
        "HIGH_ANOMALY",
        "LOW_ANOMALY",
    ):
        status = "PENDING_CONFIGURATION"
        reason = "Baseline is ready, but the official CPU score threshold is unset."

    if (
        target_max is not None
        and high_pct is not None
        and robust_scale is not None
        and target_max >= config.high_utilization_level_pct
        and high_pct < 50
    ):
        reason += (
            f" A brief peak reached {target_max:.2f}% CPU, but only "
            f"{high_pct:.2f}% of readings reached "
            f"{config.high_utilization_level_pct:.1f}%; peak values do not "
            "override the median-based decision."
        )
    elif (
        target_mean is not None
        and target_median is not None
        and robust_scale is not None
        and target_mean - target_median > robust_scale
    ):
        reason += (
            " The mean exceeds the median, indicating a right-tailed "
            "target distribution; mean and maximum are explanatory only."
        )

    return BucketScore(
        status=status,
        score=signed_score,
        threshold=config.score_threshold,
        baseline_median_pct=baseline_median,
        baseline_mad_pct=baseline_mad,
        robust_scale_pct=robust_scale,
        cpu_deviation_pct=deviation,
        expected_lower_pct=(
            metric_score.expected_lower
            if config.score_threshold is not None
            else None
        ),
        expected_upper_pct=(
            metric_score.expected_upper
            if config.score_threshold is not None
            else None
        ),
        target_mean_pct=target_mean,
        target_median_pct=target_median,
        target_max_pct=target_max,
        high_utilization_pct=high_pct,
        scoring_version=config.effective_version,
        reason=reason,
    )
