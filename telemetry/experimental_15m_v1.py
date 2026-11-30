"""Offline, versioned within-bucket evidence scorer for 15-minute evaluation."""

from __future__ import annotations

from dataclasses import dataclass
import math
import statistics
from typing import Literal, Sequence

Metric = Literal["cpu", "ram", "tps"]
Direction = Literal["HIGH", "LOW"]
WINDOW_SECONDS = 900
SCAN_DURATIONS_SECONDS = (60, 180, 300, 900)
SCAN_STRIDE_SECONDS = 5
POINT_ABNORMAL_Z = 2.5
VERSION = "experimental-15m-evidence-v1"

_METRIC_LIMITS: dict[Metric, tuple[float, float | None]] = {
    "cpu": (1.0, 100.0),
    "ram": (1.0, 100.0),
    "tps": (150.0, None),
}


@dataclass(frozen=True)
class MetricReference:
    metric: Metric
    expected_by_second: tuple[float, ...]
    scale_by_second: tuple[float, ...]
    bucket_medians: tuple[float, ...]
    bucket_median: float
    bucket_mad: float
    reference_bucket_count: int


@dataclass(frozen=True)
class BucketEvidence:
    metric: Metric
    direction: Direction
    target_median: float
    target_mean: float
    target_p95: float
    target_maximum: float
    scan_score: float
    whole_bucket_mean_score: float
    p95_residual_z: float
    p05_residual_z: float
    maximum_residual_z: float
    minimum_residual_z: float
    abnormal_sample_count: int
    abnormal_sample_pct: float
    longest_abnormal_run_seconds: int
    abnormal_interval_count: int
    feature_values: tuple[float, ...]


@dataclass(frozen=True)
class Detection:
    metric: Metric
    direction: Direction
    score: float
    threshold: float
    status: Literal["NORMAL", "HIGH_ANOMALY", "LOW_ANOMALY"]
    reason: str


def _validate_series(
    values: Sequence[float],
    metric: Metric,
    *,
    expected_length: int | None = None,
) -> tuple[float, ...]:
    if expected_length is not None and len(values) != expected_length:
        raise ValueError(
            f"{metric.upper()} series must contain {expected_length} readings."
        )
    _, upper_bound = _METRIC_LIMITS[metric]
    validated = tuple(float(value) for value in values)
    if not validated:
        raise ValueError(f"{metric.upper()} series must not be empty.")
    for value in validated:
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"{metric.upper()} values must be finite and non-negative.")
        if upper_bound is not None and value > upper_bound:
            raise ValueError(
                f"{metric.upper()} values must not exceed {upper_bound:g}."
            )
        if metric == "tps" and not value.is_integer():
            raise ValueError("TPS values must be whole numbers.")
    return validated


def build_metric_reference(
    metric: Metric,
    reference_buckets: Sequence[Sequence[float]],
) -> MetricReference:
    """Build a fixed session/slot reference from clean, complete 15-minute days."""
    if len(reference_buckets) < 7:
        raise ValueError("At least seven complete reference buckets are required.")
    buckets = tuple(
        _validate_series(bucket, metric, expected_length=WINDOW_SECONDS)
        for bucket in reference_buckets
    )
    expected: list[float] = []
    scales: list[float] = []
    scale_floor, _ = _METRIC_LIMITS[metric]
    for second in range(WINDOW_SECONDS):
        readings = [bucket[second] for bucket in buckets]
        center = statistics.median(readings)
        mad = statistics.median(abs(value - center) for value in readings)
        expected.append(center)
        scales.append(max(1.4826 * mad, scale_floor))
    bucket_medians = tuple(statistics.median(bucket) for bucket in buckets)
    bucket_center = statistics.median(bucket_medians)
    bucket_mad = statistics.median(
        abs(value - bucket_center) for value in bucket_medians
    )
    return MetricReference(
        metric=metric,
        expected_by_second=tuple(expected),
        scale_by_second=tuple(scales),
        bucket_medians=bucket_medians,
        bucket_median=bucket_center,
        bucket_mad=bucket_mad,
        reference_bucket_count=len(buckets),
    )


def _scan_scores(z_scores: Sequence[float]) -> tuple[float, Direction]:
    prefix = [0.0]
    for value in z_scores:
        prefix.append(prefix[-1] + value)
    best_score = -math.inf
    best_direction: Direction = "HIGH"
    length = len(z_scores)
    for duration in SCAN_DURATIONS_SECONDS:
        if duration > length:
            continue
        starts = list(range(0, length - duration + 1, SCAN_STRIDE_SECONDS))
        final_start = length - duration
        if not starts or starts[-1] != final_start:
            starts.append(final_start)
        normalization = math.sqrt(duration)
        for start in starts:
            signed_score = (prefix[start + duration] - prefix[start]) / normalization
            if abs(signed_score) > best_score:
                best_score = abs(signed_score)
                best_direction = "HIGH" if signed_score >= 0 else "LOW"
    if not math.isfinite(best_score):
        raise ValueError("No supported scan duration fits the target bucket.")
    return best_score, best_direction


def _abnormal_runs(
    z_scores: Sequence[float], direction: Direction
) -> tuple[int, int, int]:
    sign = 1.0 if direction == "HIGH" else -1.0
    abnormal = [sign * value >= POINT_ABNORMAL_Z for value in z_scores]
    count = sum(abnormal)
    longest = 0
    intervals = 0
    current = 0
    for is_abnormal in abnormal:
        if is_abnormal:
            if current == 0:
                intervals += 1
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return count, longest, intervals


def ordered_target_value(values: Sequence[float], quantile: float) -> float:
    ordered = sorted(values)
    return ordered[int(quantile * (len(ordered) - 1))]


def score_bucket_evidence(
    metric: Metric,
    target_values: Sequence[float],
    reference: MetricReference,
) -> BucketEvidence:
    """Compute interpretable distributional, persistence, and scan evidence."""
    if reference.metric != metric:
        raise ValueError("Metric reference does not match the target metric.")
    target = _validate_series(
        target_values, metric, expected_length=WINDOW_SECONDS
    )
    z_scores = tuple(
        (value - expected) / scale
        for value, expected, scale in zip(
            target, reference.expected_by_second, reference.scale_by_second
        )
    )
    scan_score, direction = _scan_scores(z_scores)
    abnormal_count, longest_run, interval_count = _abnormal_runs(
        z_scores, direction
    )
    ordered = sorted(z_scores)
    p05 = ordered[int(0.05 * (len(ordered) - 1))]
    p95 = ordered[int(0.95 * (len(ordered) - 1))]
    return BucketEvidence(
        metric=metric,
        direction=direction,
        target_median=statistics.median(target),
        target_mean=statistics.fmean(target),
        target_p95=ordered_target_value(target, 0.95),
        target_maximum=max(target),
        scan_score=scan_score,
        whole_bucket_mean_score=(
            statistics.fmean(z_scores) * math.sqrt(len(z_scores))
        ),
        p95_residual_z=p95,
        p05_residual_z=p05,
        maximum_residual_z=max(z_scores),
        minimum_residual_z=min(z_scores),
        abnormal_sample_count=abnormal_count,
        abnormal_sample_pct=100.0 * abnormal_count / len(target),
        longest_abnormal_run_seconds=longest_run,
        abnormal_interval_count=interval_count,
        feature_values=z_scores,
    )


def score_median_baseline(
    metric: Metric,
    target_values: Sequence[float],
    reference: MetricReference,
    *,
    threshold: float,
) -> Detection:
    """Apply the official median/MAD formula to a fixed comparable reference."""
    target = _validate_series(target_values, metric)
    target_median = statistics.median(target)
    scale_floor, _ = _METRIC_LIMITS[metric]
    scale = max(1.4826 * reference.bucket_mad, scale_floor)
    signed_score = (target_median - reference.bucket_median) / scale
    direction: Direction = "HIGH" if signed_score >= 0 else "LOW"
    score = abs(signed_score)
    status: Literal["NORMAL", "HIGH_ANOMALY", "LOW_ANOMALY"] = (
        f"{direction}_ANOMALY" if score >= threshold else "NORMAL"
    )
    return Detection(
        metric=metric,
        direction=direction,
        score=score,
        threshold=threshold,
        status=status,
        reason=(
            f"{VERSION}: {metric.upper()} target median {target_median:.4f}, "
            f"reference median {reference.bucket_median:.4f}, "
            f"robust scale {scale:.4f}, score {score:.4f}, "
            f"threshold {threshold:.4f}."
        ),
    )


def within_bucket_detection(
    evidence: BucketEvidence, *, threshold: float
) -> Detection:
    status: Literal["NORMAL", "HIGH_ANOMALY", "LOW_ANOMALY"] = (
        f"{evidence.direction}_ANOMALY"
        if evidence.scan_score >= threshold
        else "NORMAL"
    )
    return Detection(
        metric=evidence.metric,
        direction=evidence.direction,
        score=evidence.scan_score,
        threshold=threshold,
        status=status,
        reason=(
            f"{VERSION}: {evidence.metric.upper()} {evidence.direction} "
            f"scan score {evidence.scan_score:.4f} across 60/180/300/900-second "
            f"windows; {evidence.abnormal_sample_count}/900 abnormal samples "
            f"({evidence.abnormal_sample_pct:.3f}%), longest run "
            f"{evidence.longest_abnormal_run_seconds}s in "
            f"{evidence.abnormal_interval_count} intervals; threshold "
            f"{threshold:.4f}."
        ),
    )


def multi_signal_detection(
    metric: Metric,
    evidence_by_metric: dict[Metric, BucketEvidence],
    *,
    threshold: float,
) -> Detection:
    """Score whole-bucket evidence and limited same-direction metric support."""
    own = evidence_by_metric[metric]
    sign = 1.0 if own.direction == "HIGH" else -1.0
    own_mean = sign * own.whole_bucket_mean_score
    own_tail = sign * (
        own.p95_residual_z if own.direction == "HIGH" else -own.p05_residual_z
    )
    supporting_scores = [
        sign * other.whole_bucket_mean_score
        for other_metric, other in evidence_by_metric.items()
        if other_metric != metric and other.direction == own.direction
    ]
    supporting = max((value for value in supporting_scores if value > 0), default=0.0)
    score = max(own_mean, own_tail) + 0.15 * supporting
    status: Literal["NORMAL", "HIGH_ANOMALY", "LOW_ANOMALY"] = (
        f"{own.direction}_ANOMALY" if score >= threshold else "NORMAL"
    )
    return Detection(
        metric=metric,
        direction=own.direction,
        score=score,
        threshold=threshold,
        status=status,
        reason=(
            f"{VERSION}: {metric.upper()} {own.direction} whole-bucket "
            f"mean={own_mean:.4f}, tail={own_tail:.4f}, supporting metric "
            f"evidence={supporting:.4f}; score {score:.4f}, "
            f"threshold {threshold:.4f}."
        ),
    )


def combined_detection(
    metric: Metric,
    evidence_by_metric: dict[Metric, BucketEvidence],
    *,
    threshold: float,
    minimum_abnormal_run_seconds: int = 0,
) -> Detection:
    """Use within-bucket scan evidence with capped corroboration."""
    if minimum_abnormal_run_seconds < 0:
        raise ValueError("minimum_abnormal_run_seconds must be non-negative.")
    own = evidence_by_metric[metric]
    sign = 1.0 if own.direction == "HIGH" else -1.0
    supporting_scores = [
        sign * other.whole_bucket_mean_score
        for other_metric, other in evidence_by_metric.items()
        if other_metric != metric and other.direction == own.direction
    ]
    supporting = max((value for value in supporting_scores if value > 0), default=0.0)
    score = own.scan_score + min(1.0, 0.15 * supporting)
    persistence_satisfied = (
        minimum_abnormal_run_seconds == 0
        or own.longest_abnormal_run_seconds >= minimum_abnormal_run_seconds
    )
    status: Literal["NORMAL", "HIGH_ANOMALY", "LOW_ANOMALY"] = (
        f"{own.direction}_ANOMALY"
        if score >= threshold and persistence_satisfied
        else "NORMAL"
    )
    return Detection(
        metric=metric,
        direction=own.direction,
        score=score,
        threshold=threshold,
        status=status,
        reason=(
            f"{VERSION}: {metric.upper()} {own.direction} within-bucket "
            f"scan={own.scan_score:.4f}, capped supporting evidence="
            f"{min(1.0, 0.15 * supporting):.4f}; score {score:.4f}, "
            f"threshold {threshold:.4f}; longest abnormal run "
            f"{own.longest_abnormal_run_seconds}s, required "
            f"{minimum_abnormal_run_seconds}s."
        ),
    )
