"""Isolated multi-timescale experimental detector; Phase 11.10 stays untouched."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import csv
import json
from pathlib import Path
import sqlite3
import statistics
from typing import Any

from telemetry.experimental_shadow import METRICS

BUCKET_SECONDS = 900
MINUTE_SECONDS = 60
ROLLING_STRIDE_SECONDS = 15
DEFAULT_ROBUST_Z_THRESHOLD = 3.5


def _median_and_scale(
    values: list[float], *, scale_floor: float = 1.0
) -> tuple[float, float]:
    center = statistics.median(values)
    mad = statistics.median(abs(value - center) for value in values)
    return center, max(1.4826 * mad, scale_floor)


def score_rolling_minute(
    target: list[float],
    references: list[list[float]],
    *,
    threshold: float = DEFAULT_ROBUST_Z_THRESHOLD,
    scale_floor: float = 1.0,
) -> dict[str, Any]:
    """Score overlapping 60-second means against seven clean aligned buckets."""
    windows = score_rolling_minutes(
        target, references, threshold=threshold, scale_floor=scale_floor
    )
    persistent = [
        window for window in windows
        if window["longest_abnormal_run_seconds"] >= 10
    ]
    best = max(persistent or windows, key=lambda window: window["score"])
    best["persistence_required_seconds"] = 10
    best["status"] = (
        f"{best['direction']}_ANOMALY"
        if best["score"] >= threshold
        and best["longest_abnormal_run_seconds"] >= 10
        else "NORMAL"
    )
    return best


def score_rolling_minutes(
    target: list[float],
    references: list[list[float]],
    *,
    threshold: float = DEFAULT_ROBUST_Z_THRESHOLD,
    scale_floor: float = 1.0,
) -> list[dict[str, Any]]:
    """Score 60-second windows at 15-second steps and apply a 10s run gate."""
    if len(target) < MINUTE_SECONDS:
        raise ValueError("Target must contain at least 60 one-second readings.")
    if len(references) < 7:
        raise ValueError("At least seven clean, complete reference buckets are required.")
    if any(len(reference) != len(target) for reference in references):
        raise ValueError("Reference windows must be aligned with the target.")
    if threshold <= 0:
        raise ValueError("threshold must be positive.")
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
        expected, scale = _median_and_scale(
            reference_means, scale_floor=scale_floor
        )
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
        abnormal_sign = 1.0 if signed_z >= 0 else -1.0
        run = longest_run = 0
        for value, center, scale in zip(
            target[start:start + MINUTE_SECONDS],
            reference_centers[start:start + MINUTE_SECONDS],
            reference_scales[start:start + MINUTE_SECONDS],
            strict=True,
        ):
            if abnormal_sign * (value - center) / scale >= 2.5:
                run += 1
                longest_run = max(longest_run, run)
            else:
                run = 0
        item["longest_abnormal_run_seconds"] = longest_run
        item["threshold"] = threshold
        item["persistence_required_seconds"] = 10
        item["status"] = (
            f"{item['direction']}_ANOMALY"
            if item["score"] >= threshold and longest_run >= 10
            else "NORMAL"
        )
        item["rolling_window_seconds"] = MINUTE_SECONDS
        results.append(item)
    expected_windows = (len(target) - MINUTE_SECONDS) // ROLLING_STRIDE_SECONDS + 1
    if len(results) != expected_windows:
        raise RuntimeError(f"Expected {expected_windows} rolling windows, got {len(results)}.")
    return results


def _clean_references(
    connection: sqlite3.Connection, phase: str, slot: str
) -> dict[str, list[list[float]]]:
    buckets = connection.execute(
        """
        SELECT bucket_start_utc, bucket_end_utc
        FROM telemetry_buckets_15m
        WHERE data_origin='historical_synthetic'
          AND trading_date < '2026-11-06'
          AND session_phase=? AND slot_start_local=?
          AND is_complete=1 AND is_contaminated=0 AND is_trading_day=1
          AND confirmed_anomalous=0 AND structural_invalid_count=0
          AND duplicate_second_count=0 AND injected_sample_count=0
          AND unique_second_count=900 AND coverage_pct=100
        ORDER BY trading_date DESC, bucket_start_utc DESC LIMIT 7
        """,
        (phase, slot),
    ).fetchall()
    if len(buckets) < 7:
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
) -> dict[str, Any]:
    """Evaluate the predeclared minute detector read-only on Phase 11.17 holdout."""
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
                    baseline_connection, *key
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
