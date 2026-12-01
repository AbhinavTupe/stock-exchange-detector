"""Isolated multi-timescale experimental detector; Phase 11.10 stays untouched."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import csv
import json
import math
from pathlib import Path
import sqlite3
import statistics
from typing import Any

from telemetry.experimental_shadow import METRICS

CONFIG_PATH = Path(__file__).with_name("phase11_18_config_v1.json")


def _validate_baseline_cutoff_date(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("baseline_cutoff_date must be an ISO date (YYYY-MM-DD).")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(
            "baseline_cutoff_date must be an ISO date (YYYY-MM-DD)."
        ) from error
    if parsed.isoformat() != value:
        raise ValueError("baseline_cutoff_date must use YYYY-MM-DD format.")
    return value


@dataclass(frozen=True)
class Phase11_18Config:
    version: str
    adaptive_version: str
    sampling_interval_seconds: int
    bucket_seconds: int
    window_seconds: int
    cadence_seconds: int
    evaluation_score_threshold: float
    live_score_threshold: float
    per_sample_threshold: float
    persistence_seconds: int
    reference_count: int
    scale_floors: dict[str, float]
    baseline_cutoff_date: str
    reference_filters: dict[str, int | str]
    weekday_matching_enabled: bool
    workload_adjustment_enabled: bool
    workload_history_seconds: int
    workload_adjustment_max_scale: float
    workload_adjustment_gain: float
    workload_minimum_clean_fraction: float
    workload_suspect_scale: float


def load_phase11_18_config(path: str | Path = CONFIG_PATH) -> Phase11_18Config:
    """Load the versioned baseline config and reject schema or value drift."""
    with Path(path).open(encoding="utf-8") as file:
        raw = json.load(file)
    if not isinstance(raw, dict):
        raise ValueError("Phase 11.18 configuration must be a JSON object.")
    if set(raw) != set(Phase11_18Config.__dataclass_fields__):
        raise ValueError("Phase 11.18 configuration keys do not match its schema.")

    integer_fields = (
        "sampling_interval_seconds", "bucket_seconds", "window_seconds",
        "cadence_seconds", "persistence_seconds", "reference_count",
        "workload_history_seconds",
    )
    if any(type(raw[key]) is not int or raw[key] <= 0 for key in integer_fields):
        raise ValueError("Phase 11.18 sampling, window, and count values must be positive integers.")
    numeric_fields = (
        "evaluation_score_threshold", "live_score_threshold",
        "per_sample_threshold", "workload_adjustment_max_scale",
        "workload_minimum_clean_fraction", "workload_suspect_scale",
    )
    if any(
        type(raw[key]) not in (int, float)
        or not math.isfinite(raw[key])
        or raw[key] <= 0
        for key in numeric_fields
    ):
        raise ValueError("Phase 11.18 thresholds and adjustment bounds must be finite and positive.")
    if raw["window_seconds"] > raw["bucket_seconds"]:
        raise ValueError("Phase 11.18 window cannot exceed the bucket.")
    if (
        raw["bucket_seconds"] % raw["sampling_interval_seconds"]
        or raw["window_seconds"] % raw["sampling_interval_seconds"]
        or raw["cadence_seconds"] % raw["sampling_interval_seconds"]
    ):
        raise ValueError("Phase 11.18 sampling interval must divide the bucket, window, and cadence.")
    if raw["cadence_seconds"] > raw["window_seconds"]:
        raise ValueError("Phase 11.18 cadence cannot exceed the window.")
    if raw["workload_history_seconds"] > raw["bucket_seconds"]:
        raise ValueError("Workload history cannot exceed the bucket.")
    if (
        type(raw["workload_adjustment_gain"]) not in (int, float)
        or not math.isfinite(raw["workload_adjustment_gain"])
        or not 0 <= raw["workload_adjustment_gain"] <= 1
    ):
        raise ValueError("Workload adjustment gain must be between zero and one.")
    if raw["workload_adjustment_max_scale"] > 1:
        raise ValueError("Workload adjustment maximum scale must not exceed one.")
    if (
        type(raw["workload_minimum_clean_fraction"]) not in (int, float)
        or not math.isfinite(raw["workload_minimum_clean_fraction"])
        or not 0 < raw["workload_minimum_clean_fraction"] <= 1
    ):
        raise ValueError("Workload clean-history fraction must be in (0, 1].")
    if type(raw["weekday_matching_enabled"]) is not bool or type(
        raw["workload_adjustment_enabled"]
    ) is not bool:
        raise ValueError("Phase 11.18 mode switches must be booleans.")
    if not isinstance(raw["version"], str) or not raw["version"]:
        raise ValueError("Phase 11.18 configuration version is required.")
    if not isinstance(raw["adaptive_version"], str) or not raw["adaptive_version"]:
        raise ValueError("Phase 11.18 adaptive configuration version is required.")
    _validate_baseline_cutoff_date(raw["baseline_cutoff_date"])

    floors = raw["scale_floors"]
    if (
        not isinstance(floors, dict)
        or set(floors) != set(METRICS)
        or any(
            type(value) not in (int, float)
            or not math.isfinite(value)
            or value <= 0
            for value in floors.values()
        )
    ):
        raise ValueError("Phase 11.18 scale floors must be positive for every metric.")
    filters = raw["reference_filters"]
    filter_keys = {
        "data_origin", "is_complete", "is_contaminated", "is_trading_day",
        "confirmed_anomalous", "structural_invalid_count",
        "duplicate_second_count", "injected_sample_count",
        "unique_second_count", "coverage_pct",
    }
    if (
        not isinstance(filters, dict)
        or set(filters) != filter_keys
        or not isinstance(filters["data_origin"], str)
        or not filters["data_origin"]
        or any(type(value) is not int for key, value in filters.items() if key != "data_origin")
        or any(
            filters[key] not in (0, 1)
            for key in ("is_complete", "is_contaminated", "is_trading_day", "confirmed_anomalous")
        )
        or any(
            filters[key] < 0
            for key in (
                "structural_invalid_count", "duplicate_second_count",
                "injected_sample_count", "unique_second_count",
            )
        )
        or filters["unique_second_count"] != raw["bucket_seconds"]
        or filters["coverage_pct"] != 100
    ):
        raise ValueError("Phase 11.18 reference filters are invalid.")
    return Phase11_18Config(
        **{
            **raw,
            "scale_floors": {key: float(value) for key, value in floors.items()},
        }
    )


PHASE11_18_CONFIG = load_phase11_18_config()
BUCKET_SECONDS = PHASE11_18_CONFIG.bucket_seconds
MINUTE_SECONDS = PHASE11_18_CONFIG.window_seconds
ROLLING_STRIDE_SECONDS = PHASE11_18_CONFIG.cadence_seconds
DEFAULT_ROBUST_Z_THRESHOLD = PHASE11_18_CONFIG.evaluation_score_threshold
DEFAULT_BASELINE_CUTOFF_DATE = PHASE11_18_CONFIG.baseline_cutoff_date


def _median_and_scale(
    values: list[float], *, scale_floor: float = 1.0
) -> tuple[float, float]:
    if (
        not values
        or not isinstance(scale_floor, (int, float))
        or not math.isfinite(scale_floor)
        or scale_floor <= 0
    ):
        raise ValueError("Values and a positive finite scale floor are required.")
    if any(
        not isinstance(value, (int, float)) or not math.isfinite(value)
        for value in values
    ):
        raise ValueError("Values must be finite.")
    center = statistics.median(values)
    mad = statistics.median(abs(value - center) for value in values)
    return center, max(1.4826 * mad, scale_floor)


def score_rolling_minute(
    target: list[float],
    references: list[list[float]],
    *,
    threshold: float = DEFAULT_ROBUST_Z_THRESHOLD,
    scale_floor: float = 1.0,
    expected_adjustments: list[float] | None = None,
    adjustment_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Score overlapping 60-second means against seven clean aligned buckets."""
    windows = score_rolling_minutes(
        target,
        references,
        threshold=threshold,
        scale_floor=scale_floor,
        expected_adjustments=expected_adjustments,
        adjustment_reasons=adjustment_reasons,
    )
    persistent = [
        window for window in windows
        if window["longest_abnormal_run_seconds"]
        >= PHASE11_18_CONFIG.persistence_seconds
    ]
    best = max(persistent or windows, key=lambda window: window["score"])
    best["persistence_required_seconds"] = PHASE11_18_CONFIG.persistence_seconds
    best["status"] = (
        f"{best['direction']}_ANOMALY"
        if best["score"] >= threshold
        and best["longest_abnormal_run_seconds"]
        >= PHASE11_18_CONFIG.persistence_seconds
        else "NORMAL"
    )
    return best


def score_rolling_minutes(
    target: list[float],
    references: list[list[float]],
    *,
    threshold: float = DEFAULT_ROBUST_Z_THRESHOLD,
    scale_floor: float = 1.0,
    expected_adjustments: list[float] | None = None,
    adjustment_reasons: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Score 60-second windows at 15-second steps and apply a 10s run gate."""
    if len(target) < MINUTE_SECONDS:
        raise ValueError("Target must contain at least 60 one-second readings.")
    if len(references) < PHASE11_18_CONFIG.reference_count:
        raise ValueError(
            f"At least seven ({PHASE11_18_CONFIG.reference_count}) clean, complete "
            "reference buckets are required."
        )
    if any(
        not isinstance(value, (int, float)) or not math.isfinite(value)
        for value in target
    ):
        raise ValueError("Target values must be finite.")
    if any(len(reference) != len(target) for reference in references):
        raise ValueError("Reference windows must be aligned with the target.")
    if expected_adjustments is not None and len(expected_adjustments) != len(target):
        raise ValueError("Expected adjustments must align with the target samples.")
    if expected_adjustments is not None and any(
        not isinstance(value, (int, float)) or not math.isfinite(value)
        for value in expected_adjustments
    ):
        raise ValueError("Expected adjustments must be finite.")
    if adjustment_reasons is not None and (
        expected_adjustments is None or len(adjustment_reasons) != len(target)
    ):
        raise ValueError("Adjustment reasons must align with expected adjustments.")
    if (
        not isinstance(threshold, (int, float))
        or not math.isfinite(threshold)
        or threshold <= 0
    ):
        raise ValueError("threshold must be positive.")
    if (
        not isinstance(scale_floor, (int, float))
        or not math.isfinite(scale_floor)
        or scale_floor <= 0
    ):
        raise ValueError("scale_floor must be positive.")
    reference_centers: list[float] = []
    reference_scales: list[float] = []
    for offset in range(len(target)):
        center, scale = _median_and_scale(
            [reference[offset] for reference in references],
            scale_floor=scale_floor,
        )
        reference_centers.append(center)
        reference_scales.append(scale)
    results: list[dict[str, Any]] = []
    for start in range(
        0, len(target) - MINUTE_SECONDS + 1, ROLLING_STRIDE_SECONDS
    ):
        target_mean = statistics.fmean(target[start:start + MINUTE_SECONDS])
        reference_means = [
            statistics.fmean(reference[start:start + MINUTE_SECONDS])
            for reference in references
        ]
        expected_before_adjustment, scale = _median_and_scale(
            reference_means, scale_floor=scale_floor
        )
        adjustment = (
            statistics.fmean(expected_adjustments[start:start + MINUTE_SECONDS])
            if expected_adjustments is not None
            else 0.0
        )
        expected = expected_before_adjustment + adjustment
        signed_z = (target_mean - expected) / scale
        item = {
            "window_offset_seconds": start,
            "window_end_offset_seconds": start + MINUTE_SECONDS,
            "target_mean": target_mean,
            "expected_mean": expected,
            "robust_scale": scale,
            "score": abs(signed_z),
            "direction": "HIGH" if signed_z >= 0 else "LOW",
        }
        if expected_adjustments is not None:
            item["expected_before_adjustment"] = expected_before_adjustment
            item["expected_adjustment"] = adjustment
            item["expected_after_adjustment"] = expected
            if adjustment_reasons is not None:
                item["adjustment_reasons"] = sorted(
                    set(adjustment_reasons[start:start + MINUTE_SECONDS])
                )
        abnormal_sign = 1.0 if signed_z >= 0 else -1.0
        run = longest_run = 0
        for value, center, scale in zip(
            target[start:start + MINUTE_SECONDS],
            reference_centers[start:start + MINUTE_SECONDS],
            reference_scales[start:start + MINUTE_SECONDS],
            strict=True,
        ):
            if (
                abnormal_sign * (value - center) / scale
                >= PHASE11_18_CONFIG.per_sample_threshold
            ):
                run += 1
                longest_run = max(longest_run, run)
            else:
                run = 0
        item["longest_abnormal_run_seconds"] = longest_run
        item["threshold"] = threshold
        item["persistence_required_seconds"] = PHASE11_18_CONFIG.persistence_seconds
        item["status"] = (
            f"{item['direction']}_ANOMALY"
            if item["score"] >= threshold
            and longest_run >= PHASE11_18_CONFIG.persistence_seconds
            else "NORMAL"
        )
        item["rolling_window_seconds"] = MINUTE_SECONDS
        results.append(item)
    expected_windows = (len(target) - MINUTE_SECONDS) // ROLLING_STRIDE_SECONDS + 1
    if len(results) != expected_windows:
        raise RuntimeError(f"Expected {expected_windows} rolling windows, got {len(results)}.")
    return results


def calculate_workload_adjustment(
    metric: str,
    *,
    expected: float,
    robust_scale: float,
    previous_values: list[float],
    previous_reference_centers: list[float],
    previous_reference_scales: list[float],
    gain: float | None = None,
) -> dict[str, Any]:
    """Return a bounded, label-blind adjustment from clean contiguous history."""
    if metric not in PHASE11_18_CONFIG.scale_floors:
        raise ValueError(f"Unsupported Phase 11.18 metric: {metric}")
    if (
        not isinstance(expected, (int, float))
        or not isinstance(robust_scale, (int, float))
        or not math.isfinite(expected)
        or not math.isfinite(robust_scale)
        or robust_scale <= 0
    ):
        raise ValueError("Expected value and robust scale must be finite and positive.")
    selected_gain = (
        PHASE11_18_CONFIG.workload_adjustment_gain if gain is None else gain
    )
    if not math.isfinite(selected_gain) or not 0 <= selected_gain <= 1:
        raise ValueError("Workload adjustment gain must be between zero and one.")
    if not (
        len(previous_values)
        == len(previous_reference_centers)
        == len(previous_reference_scales)
    ):
        raise ValueError("Workload history and reference history must be aligned.")

    observations = [
        (value, center, scale)
        for value, center, scale in zip(
            previous_values,
            previous_reference_centers,
            previous_reference_scales,
            strict=True,
        )
        if (
            isinstance(value, (int, float))
            and isinstance(center, (int, float))
            and isinstance(scale, (int, float))
            and math.isfinite(value)
            and math.isfinite(center)
            and math.isfinite(scale)
            and scale > 0
        )
    ][-PHASE11_18_CONFIG.workload_history_seconds:]
    if len(observations) < PHASE11_18_CONFIG.workload_history_seconds:
        return {
            "expected_before_adjustment": expected,
            "expected_adjustment": 0.0,
            "expected_after_adjustment": expected,
            "reason": "warm_up_or_invalid_history",
        }

    normalized = [
        (value - center) / scale
        for value, center, scale in observations
    ]
    normalized_shift = statistics.median(normalized)
    sign = 1.0 if normalized_shift >= 0 else -1.0
    run = longest_run = 0
    for score in normalized:
        if sign * score >= PHASE11_18_CONFIG.per_sample_threshold:
            run += 1
            longest_run = max(longest_run, run)
        else:
            run = 0
    if (
        abs(normalized_shift) >= PHASE11_18_CONFIG.workload_suspect_scale
        or longest_run >= PHASE11_18_CONFIG.persistence_seconds
    ):
        return {
            "expected_before_adjustment": expected,
            "expected_adjustment": 0.0,
            "expected_after_adjustment": expected,
            "reason": "suspect_history_frozen",
        }

    clean_observations = [
        observation
        for observation, normalized_value in zip(
            observations, normalized, strict=True
        )
        if abs(normalized_value) < PHASE11_18_CONFIG.per_sample_threshold
    ]
    minimum_clean = math.ceil(
        PHASE11_18_CONFIG.workload_history_seconds
        * PHASE11_18_CONFIG.workload_minimum_clean_fraction
    )
    if len(clean_observations) < minimum_clean:
        return {
            "expected_before_adjustment": expected,
            "expected_adjustment": 0.0,
            "expected_after_adjustment": expected,
            "reason": "suspect_history_frozen",
        }
    recent_shift = statistics.median(
        value - center for value, center, _ in clean_observations
    )
    cap = PHASE11_18_CONFIG.workload_adjustment_max_scale * robust_scale
    adjustment = min(max(recent_shift, -cap), cap) * selected_gain
    return {
        "expected_before_adjustment": expected,
        "expected_adjustment": adjustment,
        "expected_after_adjustment": expected + adjustment,
        "reason": "recent_workload_adjusted" if adjustment else "no_recent_shift",
    }


def _read_reference_buckets(
    connection: sqlite3.Connection, buckets: list[sqlite3.Row]
) -> dict[str, list[list[float]]]:
    result = {metric: [] for metric in METRICS}
    for bucket in buckets:
        rows = connection.execute(
            """
            SELECT cpu_utilization_pct, ram_utilization_pct,
                   transaction_throughput_tps
            FROM telemetry_samples
            WHERE timestamp_utc >= ? AND timestamp_utc < ?
            ORDER BY timestamp_utc
            """,
            (bucket["bucket_start_utc"], bucket["bucket_end_utc"]),
        ).fetchall()
        if len(rows) != BUCKET_SECONDS:
            raise ValueError(
                f"Baseline bucket {bucket['bucket_start_utc']} is not a full "
                f"{BUCKET_SECONDS} samples."
            )
        for metric, index in zip(METRICS, range(3), strict=True):
            result[metric].append([float(row[index]) for row in rows])
    return result


def _time_aware_references(
    connection: sqlite3.Connection,
    phase: str,
    slot: str,
    *,
    evaluated_date: str,
    cutoff_date: str = DEFAULT_BASELINE_CUTOFF_DATE,
) -> dict[str, Any]:
    """Select seven clean past-only references, preferring the target weekday."""
    _validate_baseline_cutoff_date(evaluated_date)
    cutoff_date = _validate_baseline_cutoff_date(cutoff_date)
    date_limit = min(evaluated_date, cutoff_date)
    evaluated_weekday = date.fromisoformat(evaluated_date).weekday()
    sqlite_weekday = str((evaluated_weekday + 1) % 7)
    filters = PHASE11_18_CONFIG.reference_filters
    where = """
        FROM telemetry_buckets_15m
        WHERE data_origin=? AND trading_date < ?
          AND session_phase=? AND slot_start_local=?
          AND is_complete=? AND is_contaminated=? AND is_trading_day=?
          AND confirmed_anomalous=? AND structural_invalid_count=?
          AND duplicate_second_count=? AND injected_sample_count=?
          AND unique_second_count=? AND coverage_pct=?
    """
    filter_values = (
        filters["data_origin"], date_limit, phase, slot,
        filters["is_complete"], filters["is_contaminated"],
        filters["is_trading_day"], filters["confirmed_anomalous"],
        filters["structural_invalid_count"], filters["duplicate_second_count"],
        filters["injected_sample_count"], filters["unique_second_count"],
        filters["coverage_pct"],
    )
    weekday_buckets = connection.execute(
        f"""
        SELECT bucket_start_utc,bucket_end_utc,trading_date {where}
          AND strftime('%w', trading_date)=?
        ORDER BY trading_date DESC,bucket_start_utc DESC
        LIMIT ?
        """,
        (*filter_values, sqlite_weekday, PHASE11_18_CONFIG.reference_count),
    ).fetchall()
    fallback = None
    selected = weekday_buckets
    if len(weekday_buckets) < PHASE11_18_CONFIG.reference_count:
        selected = connection.execute(
            f"""
            SELECT bucket_start_utc,bucket_end_utc,trading_date {where}
            ORDER BY trading_date DESC,bucket_start_utc DESC
            LIMIT ?
            """,
            (*filter_values, PHASE11_18_CONFIG.reference_count),
        ).fetchall()
        fallback = "current_matching"
    ready = len(selected) == PHASE11_18_CONFIG.reference_count
    values = _read_reference_buckets(connection, selected) if ready else {
        metric: [] for metric in METRICS
    }
    return {
        "references": values,
        "reference_dates": [row["trading_date"] for row in selected],
        "fallback": fallback,
        "ready": ready,
        "required_reference_count": PHASE11_18_CONFIG.reference_count,
    }


def _current_reference_dates(
    connection: sqlite3.Connection,
    phase: str,
    slot: str,
    *,
    cutoff_date: str = DEFAULT_BASELINE_CUTOFF_DATE,
) -> list[str]:
    """Return dates for the unchanged cutoff-based reference selector."""
    cutoff_date = _validate_baseline_cutoff_date(cutoff_date)
    filters = PHASE11_18_CONFIG.reference_filters
    rows = connection.execute(
        """
        SELECT trading_date
        FROM telemetry_buckets_15m
        WHERE data_origin=? AND trading_date < ?
          AND session_phase=? AND slot_start_local=?
          AND is_complete=? AND is_contaminated=? AND is_trading_day=?
          AND confirmed_anomalous=? AND structural_invalid_count=?
          AND duplicate_second_count=? AND injected_sample_count=?
          AND unique_second_count=? AND coverage_pct=?
        ORDER BY trading_date DESC,bucket_start_utc DESC
        LIMIT ?
        """,
        (
            filters["data_origin"], cutoff_date, phase, slot,
            filters["is_complete"], filters["is_contaminated"],
            filters["is_trading_day"], filters["confirmed_anomalous"],
            filters["structural_invalid_count"], filters["duplicate_second_count"],
            filters["injected_sample_count"], filters["unique_second_count"],
            filters["coverage_pct"],
            PHASE11_18_CONFIG.reference_count,
        ),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _clean_references(
    connection: sqlite3.Connection,
    phase: str,
    slot: str,
    *,
    cutoff_date: str = DEFAULT_BASELINE_CUTOFF_DATE,
) -> dict[str, list[list[float]]]:
    cutoff_date = _validate_baseline_cutoff_date(cutoff_date)
    filters = PHASE11_18_CONFIG.reference_filters
    buckets = connection.execute(
        """
        SELECT bucket_start_utc, bucket_end_utc
        FROM telemetry_buckets_15m
        WHERE data_origin=?
          AND trading_date < ?
          AND session_phase=? AND slot_start_local=?
          AND is_complete=? AND is_contaminated=? AND is_trading_day=?
          AND confirmed_anomalous=? AND structural_invalid_count=?
          AND duplicate_second_count=? AND injected_sample_count=?
          AND unique_second_count=? AND coverage_pct=?
        ORDER BY trading_date DESC, bucket_start_utc DESC LIMIT ?
        """,
        (
            filters["data_origin"], cutoff_date, phase, slot,
            filters["is_complete"], filters["is_contaminated"],
            filters["is_trading_day"], filters["confirmed_anomalous"],
            filters["structural_invalid_count"], filters["duplicate_second_count"],
            filters["injected_sample_count"], filters["unique_second_count"],
            filters["coverage_pct"], PHASE11_18_CONFIG.reference_count,
        ),
    ).fetchall()
    if len(buckets) < PHASE11_18_CONFIG.reference_count:
        raise ValueError(f"Only {len(buckets)} clean baseline buckets for {phase}/{slot}.")
    result = {metric: [] for metric in METRICS}
    for start, end in buckets:
        rows = connection.execute(
            """
            SELECT cpu_utilization_pct, ram_utilization_pct,
                   transaction_throughput_tps
            FROM telemetry_samples
            WHERE timestamp_utc >= ? AND timestamp_utc < ?
            ORDER BY timestamp_utc
            """,
            (start, end),
        ).fetchall()
        if len(rows) != BUCKET_SECONDS:
            raise ValueError(f"Baseline bucket {start} is not a full 900 samples.")
        for metric, index in zip(METRICS, range(3), strict=True):
            result[metric].append([float(row[index]) for row in rows])
    return result


def evaluate_phase11_17(
    evaluation_database: str | Path,
    baseline_database: str | Path,
    output_csv: str | Path,
    *,
    threshold: float = DEFAULT_ROBUST_Z_THRESHOLD,
    baseline_cutoff_date: str = DEFAULT_BASELINE_CUTOFF_DATE,
) -> dict[str, Any]:
    """Evaluate the predeclared minute detector read-only on Phase 11.17 holdout."""
    baseline_cutoff_date = _validate_baseline_cutoff_date(baseline_cutoff_date)
    evaluation = Path(evaluation_database).resolve()
    baseline = Path(baseline_database).resolve()
    output = Path(output_csv).resolve()
    with sqlite3.connect(evaluation) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        targets = connection.execute(
            """
            SELECT bucket_start_utc,bucket_end_utc,session_phase,slot_start_local,
                   sample_count,unique_second_count,is_complete
            FROM telemetry_buckets_15m
            WHERE data_origin='accelerated_simulation' AND is_complete=1
            ORDER BY bucket_start_utc
            """
        ).fetchall()
        labels = connection.execute(
            """
            SELECT bucket_start_utc,metric,is_anomaly,severity,
                   injection_start_utc,injection_end_utc,injection_duration_seconds
            FROM phase11_17_ground_truth
            """
        ).fetchall()
        official_rows = connection.execute(
            "ATTACH DATABASE ? AS modeldb", (str(evaluation.with_name(
                f'{evaluation.stem}.experimental-shadow.sqlite3'
            )),)
        )
        decisions = connection.execute(
            """
            SELECT bucket_start_utc,metric,experimental_status,score,threshold,
                   readiness_state,baseline_bucket_count,baseline_median,
                   target_median,isolation_forest_status,isolation_forest_score,
                   model_agreement,explanation
            FROM modeldb.shadow_decisions
            WHERE data_origin='accelerated_simulation'
            """
        ).fetchall()
        samples_by_bucket: dict[str, dict[str, list[float]]] = {}
        for target in targets:
            rows = connection.execute(
                """
                SELECT timestamp_utc,cpu_utilization_pct,ram_utilization_pct,
                       transaction_throughput_tps
                FROM telemetry_samples
                WHERE timestamp_utc>=? AND timestamp_utc<?
                ORDER BY timestamp_utc
                """,
                (target["bucket_start_utc"], target["bucket_end_utc"]),
            ).fetchall()
            if len(rows) != BUCKET_SECONDS or target["sample_count"] != BUCKET_SECONDS or target["unique_second_count"] != BUCKET_SECONDS:
                raise ValueError(f"Bucket {target['bucket_start_utc']} is not exactly 900 unique samples.")
            samples_by_bucket[target["bucket_start_utc"]] = {
                metric: [float(row[index]) for row in rows]
                for metric, index in zip(METRICS, range(1, 4), strict=True)
            }
    labels_by_key = {(row["bucket_start_utc"], row["metric"]): row for row in labels}
    decisions_by_key = {(row["bucket_start_utc"], row["metric"]): row for row in decisions}
    if set(labels_by_key) != set(decisions_by_key):
        raise ValueError("Ground-truth labels do not pair exactly with model decisions.")
    result_rows: list[dict[str, Any]] = []
    phase11_misses = {"score_below_threshold": 0, "persistence_gate": 0}
    phase11_missed_examples = []
    with sqlite3.connect(baseline) as baseline_connection:
        baseline_connection.row_factory = sqlite3.Row
        baseline_connection.execute("PRAGMA query_only=ON")
        reference_cache: dict[tuple[str, str], dict[str, list[list[float]]]] = {}
        for target in targets:
            key = (target["session_phase"], target["slot_start_local"])
            if key not in reference_cache:
                reference_cache[key] = _clean_references(
                    baseline_connection,
                    *key,
                    cutoff_date=baseline_cutoff_date,
                )
            for metric in METRICS:
                key_row = (target["bucket_start_utc"], metric)
                truth = labels_by_key[key_row]
                original = decisions_by_key[key_row]
                minute = score_rolling_minute(
                    samples_by_bucket[target["bucket_start_utc"]][metric],
                    reference_cache[(target["session_phase"], target["slot_start_local"])][metric],
                    threshold=threshold,
                )
                actual = bool(truth["is_anomaly"])
                phase_pred = original["experimental_status"] in ("HIGH_ANOMALY", "LOW_ANOMALY")
                minute_pred = minute["status"] in ("HIGH_ANOMALY", "LOW_ANOMALY")
                agreement = (
                    "AGREE" if phase_pred == minute_pred else "DISAGREE"
                )
                if actual and not phase_pred:
                    explanation = original["explanation"]
                    cause = (
                        "score_below_threshold"
                        if float(original["score"] or 0) < float(original["threshold"] or 0)
                        else "persistence_gate"
                    )
                    phase11_misses[cause] += 1
                    if len(phase11_missed_examples) < 12:
                        phase11_missed_examples.append({
                            "bucket_start_utc": target["bucket_start_utc"],
                            "metric": metric,
                            "severity": truth["severity"],
                            "score": original["score"],
                            "threshold": original["threshold"],
                            "explanation": explanation,
                        })
                result_rows.append({
                    "bucket_start_utc": target["bucket_start_utc"],
                    "bucket_end_utc": target["bucket_end_utc"],
                    "session": target["session_phase"],
                    "metric": metric,
                    "sample_count": target["sample_count"],
                    "ground_truth": "ANOMALY" if actual else "NORMAL",
                    "severity": truth["severity"],
                    "injection_start_utc": truth["injection_start_utc"],
                    "injection_end_utc": truth["injection_end_utc"],
                    "injection_duration_seconds": truth["injection_duration_seconds"],
                    "phase11_10_status": original["experimental_status"],
                    "phase11_10_score": original["score"],
                    "phase11_10_threshold": original["threshold"],
                    "phase11_10_readiness": original["readiness_state"],
                    "phase11_10_reason": original["explanation"],
                    "isolation_forest_status": original["isolation_forest_status"],
                    "isolation_forest_score": original["isolation_forest_score"],
                    "phase11_18_1m_status": minute["status"],
                    "phase11_18_1m_score": minute["score"],
                    "phase11_18_1m_threshold": minute["threshold"],
                    "phase11_18_1m_window_start_offset_seconds": minute["window_offset_seconds"],
                    "phase11_18_1m_expected": minute["expected_mean"],
                    "phase11_18_1m_actual": minute["target_mean"],
                    "phase11_18_1m_direction": minute["direction"],
                    "phase11_10_vs_phase11_18": agreement,
                })
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(result_rows[0]))
        writer.writeheader()
        writer.writerows(result_rows)
    return {
        "threshold_robust_z": threshold,
        "test_decisions": len(result_rows),
        "phase11_10_misses": phase11_misses,
        "phase11_10_missed_examples": phase11_missed_examples,
        "results": result_rows,
        "result_csv": str(output),
    }
