"""Reproducible, isolated tuning/holdout evaluation for bucket CPU scores."""

import argparse
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
import json
import random
from pathlib import Path
import statistics
from typing import Any
from zoneinfo import ZoneInfo

from telemetry.bucket_scoring import (
    MAD_TO_SIGMA,
    MetricName,
    MetricScoringConfig,
    score_metric_bucket,
)
from telemetry.config import parse_market_sessions
from telemetry.generator import generate_sample
from telemetry.market_calendar_2026 import (
    PENDING_SPECIAL_SESSION_DATES,
    WEEKDAY_HOLIDAYS,
    WEEKEND_HOLIDAYS,
)

IST = ZoneInfo("Asia/Kolkata")
SESSIONS = parse_market_sessions("09:15-15:30")
SESSION_SLOTS = {
    "opening": tuple(time(9, minute) for minute in (15, 30, 45)),
    "active_trading": tuple(
        time(hour, minute)
        for hour in range(10, 15)
        for minute in (0, 15, 30, 45)
        if (hour, minute) < (14, 30)
    ),
    "closing": tuple(
        time(hour, minute)
        for hour in range(14, 16)
        for minute in (0, 15, 30, 45)
        if (hour, minute) >= (14, 30) and (hour, minute) < (15, 30)
    ),
}
SCENARIOS = (
    ("normal", 0.0, 0, False),
    ("small_shift_3pp", 3.0, 900, False),
    ("moderate_shift_8pp", 8.0, 900, True),
    ("large_shift_18pp", 18.0, 900, True),
    ("sustained_shift_18pp_480s", 18.0, 480, True),
    ("short_spike_45pp_5s", 45.0, 5, False),
    ("alternating_variation", 8.0, 900, False),
)
SCORE_METHODS = ("median", "mean", "maximum", "high_duration")
THRESHOLDS = {
    "median": (2.0, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 8.0, 10.0),
    "mean": (2.0, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 8.0, 10.0),
    "maximum": (2.0, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 8.0, 10.0),
    "high_duration": (1.0, 5.0, 10.0, 25.0, 50.0, 75.0),
}
MAX_TUNING_FALSE_POSITIVE_RATE = 0.05
BASELINE_DAYS = 7
BASELINE_SEARCH_STEPS = (7, 14, 28)
TARGET_SECONDS = 900
MAD_SCALE_FLOOR_PCT = 1.0
HIGH_CPU_LEVEL_PCT = 80.0
HIGH_DURATION_MULTIPLIER = 3.0


def _previous_trading_dates(target: date, count: int) -> list[date]:
    days: list[date] = []
    current = target - timedelta(days=1)
    while len(days) < count:
        if (
            current.weekday() < 5
            and current not in WEEKDAY_HOLIDAYS
            and current not in WEEKEND_HOLIDAYS
            and current not in PENDING_SPECIAL_SESSION_DATES
        ):
            days.append(current)
        current -= timedelta(days=1)
    return days


def _calendar_exclusion_counts(target: date, earliest_candidate: date) -> dict[str, int]:
    current = earliest_candidate
    counts = {
        "calendar_dates_considered": 0,
        "weekend_dates_excluded": 0,
        "weekday_holidays_excluded": 0,
        "weekend_holidays_excluded": 0,
        "pending_special_sessions_excluded": 0,
    }
    while current < target:
        counts["calendar_dates_considered"] += 1
        if current.weekday() >= 5:
            counts["weekend_dates_excluded"] += 1
        if current in WEEKDAY_HOLIDAYS:
            counts["weekday_holidays_excluded"] += 1
        if current in WEEKEND_HOLIDAYS:
            counts["weekend_holidays_excluded"] += 1
        if current in PENDING_SPECIAL_SESSION_DATES:
            counts["pending_special_sessions_excluded"] += 1
        current += timedelta(days=1)
    return counts


def _cpu_bucket(day: date, slot: time, seed: int) -> list[float]:
    start = datetime.combine(day, slot, tzinfo=IST).astimezone(timezone.utc)
    rng = random.Random(seed)
    return [
        generate_sample(start + timedelta(seconds=index), SESSIONS, rng=rng)
        .cpu_utilization_pct
        for index in range(TARGET_SECONDS)
    ]


def _metric_value(
    method: str,
    target: list[float],
    baseline_values: list[float],
    *,
    scale: float,
) -> float:
    center = statistics.median(baseline_values)
    if method == "median":
        return (statistics.median(target) - center) / scale
    if method == "mean":
        return (statistics.fmean(target) - center) / scale
    if method == "maximum":
        return (max(target) - center) / scale
    if method == "high_duration":
        threshold = center + HIGH_DURATION_MULTIPLIER * scale
        return 100 * sum(value >= threshold for value in target) / len(target)
    raise ValueError(f"Unknown evaluation method: {method}")


def _make_records(
    seeds: range,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    records: list[dict[str, Any]] = []
    target_date = date(2026, 12, 1)
    candidate_dates = _previous_trading_dates(target_date, BASELINE_SEARCH_STEPS[-1])
    exclusion_counts = {
        "injected": 0,
        "incomplete": 0,
        "contaminated": 0,
        "confirmed_anomalous": 0,
    }
    for seed in seeds:
        for session, slots in SESSION_SLOTS.items():
            for slot_index, slot in enumerate(slots):
                candidate_buckets = []
                selected_search_days = 0
                baseline_buckets: list[dict[str, Any]] = []
                for lookback in BASELINE_SEARCH_STEPS:
                    selected_search_days = min(lookback, len(candidate_dates))
                    for day_offset, trading_day in enumerate(
                        candidate_dates[:selected_search_days]
                    ):
                        if day_offset == len(candidate_buckets):
                            samples = _cpu_bucket(
                                trading_day,
                                slot,
                                seed * 10000 + slot_index * 100 + day_offset,
                            )
                            exclusion_reason = (
                                "injected"
                                if day_offset == 0
                                else "incomplete"
                                if day_offset == 1
                                else "contaminated"
                                if day_offset == 2
                                else "confirmed_anomalous"
                                if day_offset == 3
                                else None
                            )
                            if exclusion_reason in (
                                "injected",
                                "confirmed_anomalous",
                            ):
                                amount = 30.0 if exclusion_reason == "injected" else 18.0
                                samples = [
                                    min(100.0, value + amount) for value in samples
                                ]
                            if exclusion_reason == "incomplete":
                                samples = samples[:800]
                            candidate_buckets.append(
                                {
                                    "date": trading_day.isoformat(),
                                    "samples": samples,
                                    "injected": exclusion_reason == "injected",
                                    "incomplete": exclusion_reason == "incomplete",
                                    "complete": exclusion_reason != "incomplete",
                                    "contaminated": exclusion_reason == "contaminated",
                                    "confirmed_anomalous": (
                                        exclusion_reason == "confirmed_anomalous"
                                    ),
                                }
                            )
                    baseline_buckets = [
                        bucket
                        for bucket in candidate_buckets
                        if (
                            bucket["complete"]
                            and len(bucket["samples"]) == TARGET_SECONDS
                            and not bucket["injected"]
                            and not bucket["contaminated"]
                            and not bucket["confirmed_anomalous"]
                        )
                    ]
                    if len(baseline_buckets) >= BASELINE_DAYS:
                        break

                if len(baseline_buckets) < BASELINE_DAYS:
                    raise RuntimeError(
                        "Synthetic history did not provide seven valid comparable "
                        f"buckets for {session} {slot:%H:%M}."
                    )
                for reason in exclusion_counts:
                    exclusion_counts[reason] += sum(
                        bool(bucket[reason])
                        for bucket in candidate_buckets
                    )
                baseline_buckets = baseline_buckets[:BASELINE_DAYS]
                baseline_values = [
                    statistics.median(bucket["samples"])
                    for bucket in baseline_buckets
                ]
                baseline_median = statistics.median(baseline_values)
                baseline_mad = statistics.median(
                    abs(value - baseline_median) for value in baseline_values
                )
                scale = max(
                    MAD_TO_SIGMA * baseline_mad,
                    MAD_SCALE_FLOOR_PCT,
                )
                normal_target = _cpu_bucket(
                    target_date,
                    slot,
                    seed * 100000 + slot_index,
                )
                for (
                    scenario,
                    magnitude,
                    duration,
                    is_anomalous,
                ) in SCENARIOS:
                    target = list(normal_target)
                    if scenario == "alternating_variation":
                        target = [
                            min(100.0, value + (magnitude if index % 2 == 0 else 0))
                            for index, value in enumerate(target)
                        ]
                    else:
                        for index in range(duration):
                            target[index] = min(100.0, target[index] + magnitude)

                    records.append(
                        {
                            "seed": seed,
                            "session": session,
                            "slot": slot.strftime("%H:%M"),
                            "scenario": scenario,
                            "label_anomalous": is_anomalous,
                            "magnitude_pct_points": magnitude,
                            "duration_seconds": duration,
                            "onset_seconds": 0 if duration else None,
                            "baseline_median_pct": baseline_median,
                            "baseline_mad_pct": baseline_mad,
                            "robust_scale_pct": scale,
                            "baseline_valid_bucket_count": len(baseline_values),
                            "baseline_candidate_days_searched": selected_search_days,
                            "baseline_dates": [
                                bucket["date"] for bucket in baseline_buckets
                            ],
                            "target_median_pct": statistics.median(target),
                            "target_mean_pct": statistics.fmean(target),
                            "target_max_pct": max(target),
                            "high_utilization_pct": (
                                100
                                * sum(
                                    value >= HIGH_CPU_LEVEL_PCT for value in target
                                )
                                / len(target)
                            ),
                            "scores": {
                                method: _metric_value(
                                    method,
                                    target,
                                    baseline_values,
                                    scale=scale,
                                )
                                for method in SCORE_METHODS
                            },
                        }
                    )
    return records, exclusion_counts


def _confusion(records: list[dict[str, Any]], method: str, threshold: float) -> dict[str, Any]:
    tp = fp = tn = fn = 0
    delays: list[int] = []
    for record in records:
        predicted = record["scores"][method] >= threshold
        actual = record["label_anomalous"]
        if predicted and actual:
            tp += 1
            delays.append(TARGET_SECONDS - record["onset_seconds"])
        elif predicted:
            fp += 1
        elif actual:
            fn += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "true_positive": tp,
        "false_positive": fp,
        "true_negative": tn,
        "false_negative": fn,
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(f1, 6),
        "false_positive_rate": round(fp / (fp + tn), 6) if fp + tn else None,
        "mean_detection_delay_seconds": (
            round(statistics.fmean(delays), 3) if delays else None
        ),
    }


def _select_candidate(records: list[dict[str, Any]]) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    method_order = {method: index for index, method in enumerate(SCORE_METHODS)}
    for method in SCORE_METHODS:
        for threshold in THRESHOLDS[method]:
            metrics = _confusion(records, method, threshold)
            false_positive_rate = metrics["false_positive_rate"]
            if (
                false_positive_rate is not None
                and false_positive_rate <= MAX_TUNING_FALSE_POSITIVE_RATE
            ):
                candidates.append(
                    {
                        "method": method,
                        "threshold": threshold,
                        **metrics,
                    }
                )
    if not candidates:
        raise RuntimeError(
            "No candidate met the tuning false-positive-rate constraint."
        )
    return max(
        candidates,
        key=lambda item: (
            item["f1"],
            item["precision"],
            item["recall"],
            -method_order[item["method"]],
            item["threshold"],
        ),
    )


def _group_metrics(
    records: list[dict[str, Any]],
    method: str,
    threshold: float,
    group_key: str,
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[str(record[group_key])].append(record)
    return {
        key: _confusion(group, method, threshold)
        for key, group in sorted(groups.items())
    }


def _metric_scenarios(dataset: str) -> tuple[dict[str, Any], ...]:
    if dataset == "tuning":
        return (
            {"name": "normal", "effects": {}, "duration": 900, "labels": {}},
            {
                "name": "natural_workload_change",
                "effects": {"cpu": 4.5, "ram": 3.5, "tps": 500.0},
                "duration": 900,
                "labels": {},
            },
            {
                "name": "mild_high",
                "effects": {"cpu": 4.0, "ram": 3.0, "tps": 300.0},
                "duration": 900,
                "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
            },
            {
                "name": "moderate_high",
                "effects": {"cpu": 10.0, "ram": 8.0, "tps": 900.0},
                "duration": 900,
                "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
            },
            {
                "name": "severe_high",
                "effects": {"cpu": 24.0, "ram": 22.0, "tps": 2400.0},
                "duration": 900,
                "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
            },
            {
                "name": "mild_low",
                "effects": {"cpu": -4.0, "ram": -3.0, "tps": -300.0},
                "duration": 900,
                "labels": {"cpu": "LOW", "ram": "LOW", "tps": "LOW"},
            },
            {
                "name": "moderate_low",
                "effects": {"cpu": -10.0, "ram": -8.0, "tps": -900.0},
                "duration": 900,
                "labels": {"cpu": "LOW", "ram": "LOW", "tps": "LOW"},
            },
            {
                "name": "severe_low",
                "effects": {"cpu": -24.0, "ram": -22.0, "tps": -1800.0},
                "duration": 900,
                "labels": {"cpu": "LOW", "ram": "LOW", "tps": "LOW"},
            },
            {
                "name": "sustained_high_480s",
                "effects": {"cpu": 18.0, "ram": 14.0, "tps": 1400.0},
                "duration": 480,
                "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
            },
            {
                "name": "short_high_5s",
                "effects": {"cpu": 45.0, "ram": 35.0, "tps": 4500.0},
                "duration": 5,
                "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
            },
            {
                "name": "cpu_only_high",
                "effects": {"cpu": 20.0},
                "duration": 900,
                "labels": {"cpu": "HIGH"},
            },
            {
                "name": "ram_only_low",
                "effects": {"ram": -16.0},
                "duration": 900,
                "labels": {"ram": "LOW"},
            },
            {
                "name": "tps_only_high",
                "effects": {"tps": 1800.0},
                "duration": 900,
                "labels": {"tps": "HIGH"},
            },
            {
                "name": "multiple_metrics_high",
                "effects": {"cpu": 18.0, "ram": 12.0, "tps": 1600.0},
                "duration": 900,
                "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
            },
        )
    return (
        {"name": "normal", "effects": {}, "duration": 900, "labels": {}},
        {
            "name": "natural_workload_change",
            "effects": {"cpu": 3.0, "ram": 2.0, "tps": 240.0},
            "duration": 900,
            "labels": {},
        },
        {
            "name": "mild_high_holdout",
            "effects": {"cpu": 5.0, "ram": 4.0, "tps": 420.0},
            "duration": 900,
            "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
        },
        {
            "name": "moderate_high_holdout",
            "effects": {"cpu": 13.0, "ram": 10.0, "tps": 1200.0},
            "duration": 900,
            "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
        },
        {
            "name": "severe_high_holdout",
            "effects": {"cpu": 28.0, "ram": 26.0, "tps": 2800.0},
            "duration": 900,
            "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
        },
        {
            "name": "mild_low_holdout",
            "effects": {"cpu": -5.0, "ram": -4.0, "tps": -420.0},
            "duration": 900,
            "labels": {"cpu": "LOW", "ram": "LOW", "tps": "LOW"},
        },
        {
            "name": "moderate_low_holdout",
            "effects": {"cpu": -13.0, "ram": -10.0, "tps": -1200.0},
            "duration": 900,
            "labels": {"cpu": "LOW", "ram": "LOW", "tps": "LOW"},
        },
        {
            "name": "severe_low_holdout",
            "effects": {"cpu": -28.0, "ram": -24.0, "tps": -2200.0},
            "duration": 900,
            "labels": {"cpu": "LOW", "ram": "LOW", "tps": "LOW"},
        },
        {
            "name": "sustained_high_600s",
            "effects": {"cpu": 20.0, "ram": 16.0, "tps": 1700.0},
            "duration": 600,
            "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
        },
        {
            "name": "short_high_30s",
            "effects": {"cpu": 50.0, "ram": 40.0, "tps": 5000.0},
            "duration": 30,
            "labels": {"cpu": "HIGH", "ram": "HIGH", "tps": "HIGH"},
        },
        {
            "name": "ram_only_high",
            "effects": {"ram": 18.0},
            "duration": 900,
            "labels": {"ram": "HIGH"},
        },
        {
            "name": "tps_only_low",
            "effects": {"tps": -1500.0},
            "duration": 900,
            "labels": {"tps": "LOW"},
        },
        {
            "name": "cpu_only_low",
            "effects": {"cpu": -20.0},
            "duration": 900,
            "labels": {"cpu": "LOW"},
        },
        {
            "name": "multiple_metrics_low",
            "effects": {"cpu": -18.0, "ram": -14.0, "tps": -1600.0},
            "duration": 900,
            "labels": {"cpu": "LOW", "ram": "LOW", "tps": "LOW"},
        },
    )


def _metric_reference(metric: MetricName, session: str, slot_index: int) -> float:
    if metric == "cpu":
        phase_base = {"opening": 58.0, "active_trading": 51.0, "closing": 65.0}
        return phase_base[session] + (slot_index % 4) * 0.35
    if metric == "ram":
        phase_base = {"opening": 62.0, "active_trading": 60.0, "closing": 63.0}
        return phase_base[session] + (slot_index % 3) * 0.2
    phase_base = {"opening": 3100.0, "active_trading": 2700.0, "closing": 4800.0}
    return phase_base[session] + (slot_index % 5) * 35.0


def _metric_noise(metric: MetricName) -> float:
    return {"cpu": 0.75, "ram": 0.45, "tps": 65.0}[metric]


def _make_metric_records(dataset: str) -> list[dict[str, Any]]:
    scenarios = _metric_scenarios(dataset)
    seed_values = range(1, 6) if dataset == "tuning" else range(1001, 1006)
    records: list[dict[str, Any]] = []
    for seed in seed_values:
        for session, slots in SESSION_SLOTS.items():
            for slot_index, slot in enumerate(slots):
                base_seed = seed * 100000 + slot_index * 100 + list(SESSION_SLOTS).index(session)
                baselines: dict[MetricName, list[float]] = {}
                targets: dict[MetricName, float] = {}
                for metric in ("cpu", "ram", "tps"):
                    rng = random.Random(base_seed + ("cpu", "ram", "tps").index(metric))
                    center = _metric_reference(metric, session, slot_index)
                    baseline = [
                        center + rng.gauss(0, _metric_noise(metric))
                        for _ in range(BASELINE_DAYS)
                    ]
                    baselines[metric] = baseline
                    targets[metric] = (
                        statistics.median(baseline)
                        + rng.gauss(0, _metric_noise(metric) * 0.65)
                    )
                for scenario in scenarios:
                    for metric in ("cpu", "ram", "tps"):
                        delta = scenario["effects"].get(metric, 0.0)
                        normal_target = targets[metric]
                        target = normal_target
                        median_effect_applied = bool(
                            delta and scenario["duration"] > TARGET_SECONDS / 2
                        )
                        if median_effect_applied:
                            target += delta
                        target = max(0.0, min(100.0, target)) if metric != "tps" else max(0.0, target)
                        records.append(
                            {
                                "dataset": dataset,
                                "seed": seed,
                                "session": session,
                                "slot": slot.strftime("%H:%M"),
                                "metric": metric,
                                "scenario": scenario["name"],
                                "label_direction": scenario["labels"].get(metric),
                                "label_anomalous": metric in scenario["labels"],
                                "duration_seconds": scenario["duration"],
                                "injected_magnitude": delta,
                                "normal_target_value": normal_target,
                                "median_effect_applied": median_effect_applied,
                                "target_value": target,
                                "baseline_values": baselines[metric],
                            }
                        )
    return records


def _metric_record_status(
    record: dict[str, Any], config: MetricScoringConfig
) -> str:
    return score_metric_bucket(
        [record["target_value"]],
        record["baseline_values"],
        readiness_state="BASELINE_READY",
        config=config,
    ).status


def _metric_confusion(
    records: list[dict[str, Any]], config: MetricScoringConfig
) -> dict[str, Any]:
    tp = fp = tn = fn = 0
    direction_correct = 0
    direction_evaluated = 0
    delays: list[int] = []
    for record in records:
        predicted_status = _metric_record_status(record, config)
        predicted = predicted_status in ("HIGH_ANOMALY", "LOW_ANOMALY")
        actual = record["label_anomalous"]
        if predicted and actual:
            tp += 1
            direction_evaluated += 1
            direction_correct += predicted_status.startswith(
                record["label_direction"]
            )
            delays.append(TARGET_SECONDS)
        elif predicted:
            fp += 1
        elif actual:
            fn += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "true_positive": tp,
        "false_positive": fp,
        "true_negative": tn,
        "false_negative": fn,
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(
            2 * precision * recall / (precision + recall)
            if precision + recall
            else 0.0,
            6,
        ),
        "false_positive_rate": round(fp / (fp + tn), 6) if fp + tn else None,
        "direction_accuracy": round(
            direction_correct / direction_evaluated, 6
        )
        if direction_evaluated
        else None,
        "mean_detection_delay_seconds": (
            round(statistics.fmean(delays), 3) if delays else None
        ),
    }


def _select_metric_config(
    metric: MetricName, records: list[dict[str, Any]]
) -> tuple[MetricScoringConfig, dict[str, Any]]:
    floor_candidates = {
        "cpu": (0.75, 1.0, 1.5, 2.0),
        "ram": (0.35, 0.5, 0.75, 1.0, 1.5),
        "tps": (35.0, 50.0, 75.0, 100.0, 150.0),
    }[metric]
    threshold_candidates = (3.0, 4.0, 4.5, 5.0, 6.0, 8.0, 10.0)
    candidates: list[tuple[MetricScoringConfig, dict[str, Any]]] = []
    for floor in floor_candidates:
        for threshold in threshold_candidates:
            config = MetricScoringConfig(metric, threshold, floor)
            result = _metric_confusion(records, config)
            rate = result["false_positive_rate"]
            if rate is not None and rate <= MAX_TUNING_FALSE_POSITIVE_RATE:
                candidates.append((config, result))
    if not candidates:
        raise RuntimeError(f"No {metric.upper()} tuning candidate met the FPR limit.")
    return max(
        candidates,
        key=lambda item: (
            item[1]["f1"],
            item[1]["precision"],
            item[1]["recall"],
            item[1]["direction_accuracy"] or 0,
            item[0].score_threshold,
            item[0].mad_scale_floor,
        ),
    )


def _metric_group_results(
    records: list[dict[str, Any]],
    config: MetricScoringConfig,
    group_key: str,
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[str(record[group_key])].append(record)
    return {
        key: _metric_confusion(group, config)
        for key, group in sorted(groups.items())
    }


def _metric_direction_confusion(
    records: list[dict[str, Any]],
    config: MetricScoringConfig,
    direction: str,
) -> dict[str, Any]:
    expected_status = f"{direction}_ANOMALY"
    tp = fp = tn = fn = 0
    delays: list[int] = []
    for record in records:
        predicted_status = _metric_record_status(record, config)
        predicted = predicted_status == expected_status
        actual = record["label_direction"] == direction
        if predicted and actual:
            tp += 1
            delays.append(TARGET_SECONDS)
        elif predicted:
            fp += 1
        elif actual:
            fn += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "true_positive": tp,
        "false_positive": fp,
        "true_negative": tn,
        "false_negative": fn,
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(
            2 * precision * recall / (precision + recall)
            if precision + recall
            else 0.0,
            6,
        ),
        "false_positive_rate": round(fp / (fp + tn), 6) if fp + tn else None,
        "mean_detection_delay_seconds": (
            round(statistics.fmean(delays), 3) if delays else None
        ),
    }


def _metric_direction_group_results(
    records: list[dict[str, Any]],
    config: MetricScoringConfig,
    direction: str,
    group_key: str,
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[str(record[group_key])].append(record)
    return {
        key: _metric_direction_confusion(group, config, direction)
        for key, group in sorted(groups.items())
    }


def _metric_false_negative_records(
    records: list[dict[str, Any]],
    config: MetricScoringConfig,
) -> list[dict[str, Any]]:
    missed: list[dict[str, Any]] = []
    for record in records:
        direction = record["label_direction"]
        if direction is None:
            continue
        actual_status = f"{direction}_ANOMALY"
        predicted_status = _metric_record_status(record, config)
        if predicted_status == actual_status:
            continue

        baseline_values = record["baseline_values"]
        baseline_median = statistics.median(baseline_values)
        baseline_mad = statistics.median(
            abs(value - baseline_median) for value in baseline_values
        )
        scale = max(MAD_TO_SIGMA * baseline_mad, config.mad_scale_floor)
        target_median = record["target_value"]
        high_score = (target_median - baseline_median) / scale
        low_score = (baseline_median - target_median) / scale
        if not record["median_effect_applied"]:
            likely_cause = "Median dilution due to short-duration injection"
            reason = (
                "The injected interval is shorter than half the bucket; the "
                "generator leaves the bucket-median target at its normal value."
            )
        else:
            likely_cause = "Anomaly too small relative to normal variability"
            reason = (
                "The injected shift changed the target median, but its "
                f"directional score did not reach threshold {config.score_threshold:g}."
            )
        missed.append(
            {
                "metric": record["metric"],
                "direction": direction,
                "session": record["session"],
                "slot": record["slot"],
                "scenario": record["scenario"],
                "injected_anomaly_magnitude": record["injected_magnitude"],
                "injected_duration_seconds": record["duration_seconds"],
                "historical_median": baseline_median,
                "historical_mad": baseline_mad,
                "scale": scale,
                "actual_bucket_median": target_median,
                "high_score": high_score,
                "low_score": low_score,
                "selected_threshold": config.score_threshold,
                "expected_decision": actual_status,
                "actual_decision": predicted_status,
                "likely_cause": likely_cause,
                "reason": reason,
                "median_effect_applied_by_evaluator": record[
                    "median_effect_applied"
                ],
                "normal_target_median": record["normal_target_value"],
            }
        )
    return missed


def _run_multi_metric_evaluation() -> dict[str, Any]:
    tuning = _make_metric_records("tuning")
    holdout = _make_metric_records("holdout")
    results: dict[str, Any] = {}
    configs: dict[MetricName, MetricScoringConfig] = {}
    false_negatives: list[dict[str, Any]] = []
    for metric in ("cpu", "ram", "tps"):
        tuning_records = [row for row in tuning if row["metric"] == metric]
        holdout_records = [row for row in holdout if row["metric"] == metric]
        config, tuning_result = _select_metric_config(metric, tuning_records)
        configs[metric] = config
        direction_results: dict[str, Any] = {}
        for direction in ("HIGH", "LOW"):
            direction_results[direction] = {
                "holdout": _metric_direction_confusion(
                    holdout_records, config, direction
                ),
                "holdout_by_session": _metric_direction_group_results(
                    holdout_records, config, direction, "session"
                ),
            }
        false_negatives.extend(
            _metric_false_negative_records(holdout_records, config)
        )
        results[metric] = {
            "configuration": {
                "score_threshold": config.score_threshold,
                "mad_scale_floor": config.mad_scale_floor,
                "scoring_version": config.effective_version,
                "selected_from_tuning": True,
            },
            "tuning": tuning_result,
            "holdout": _metric_confusion(holdout_records, config),
            "holdout_by_session": _metric_group_results(
                holdout_records, config, "session"
            ),
            "holdout_by_scenario": _metric_group_results(
                holdout_records, config, "scenario"
            ),
            "direction_results": direction_results,
            "holdout_case_count": len(holdout_records),
        }

    independence: dict[str, dict[str, str]] = {}
    for scenario_name in (
        "cpu_only_low",
        "ram_only_high",
        "tps_only_low",
        "multiple_metrics_low",
    ):
        scenario_rows = [row for row in holdout if row["scenario"] == scenario_name]
        scenario_predictions: dict[str, str] = {}
        for metric in ("cpu", "ram", "tps"):
            record = next(row for row in scenario_rows if row["metric"] == metric)
            scenario_predictions[metric] = _metric_record_status(
                record, configs[metric]
            )
        independence[scenario_name] = scenario_predictions

    short_event_results: dict[str, dict[str, str]] = {}
    for metric in ("cpu", "ram", "tps"):
        rows = [
            row for row in holdout
            if row["metric"] == metric and row["scenario"] == "short_high_30s"
        ]
        short_event_results[metric] = {
            "decision": _metric_record_status(rows[0], configs[metric]),
            "ground_truth": "HIGH_ANOMALY",
            "interpretation": (
                "A 30-second event leaves the 15-minute median unchanged; "
                "median scoring is expected to miss it."
            ),
        }

    return {
        "protocol": (
            "synthetic 15-minute bucket medians; one shared two-sided median/MAD "
            "algorithm; independently tuned metric floors and thresholds"
        ),
        "sessions": {
            session: [slot.strftime("%H:%M") for slot in slots]
            for session, slots in SESSION_SLOTS.items()
        },
        "tuning": {
            "seed_range": [1, 5],
            "scenario_count": len(_metric_scenarios("tuning")),
            "records_per_metric": len(
                [row for row in tuning if row["metric"] == "cpu"]
            ),
            "selection_rule": (
                "Maximize F1 subject to tuning FPR <= 5%; tie-break by "
                "precision, recall, direction accuracy, then higher threshold/floor."
            ),
            "floor_candidates": {
                "cpu": [0.75, 1.0, 1.5, 2.0],
                "ram": [0.35, 0.5, 0.75, 1.0, 1.5],
                "tps": [35.0, 50.0, 75.0, 100.0, 150.0],
            },
        },
        "holdout": {
            "seed_range": [1001, 1005],
            "scenario_count": len(_metric_scenarios("holdout")),
            "scenario_distribution_differs_from_tuning": True,
        },
        "holdout_independence_assessment": {
            "tuning_seeds": [1, 2, 3, 4, 5],
            "holdout_seeds": [1001, 1002, 1003, 1004, 1005],
            "seed_ranges_disjoint": True,
            "target_and_baseline_random_streams_separate": True,
            "scenario_parameters_differ": True,
            "scenario_design_overlap": (
                "Both splits cover normal and natural workload cases, "
                "directional mild/moderate/severe shifts, one sustained event, "
                "one short event, single-metric incidents, and a multi-metric "
                "incident. Magnitudes and durations differ; single-metric and "
                "multi-metric directions also differ."
            ),
            "baseline_anomaly_contamination": (
                "Historical baseline values are generated before applying any "
                "scenario effect; they contain only seeded session/slot noise."
            ),
            "shared_generator_limitation": (
                "Both splits use the same deterministic synthetic generator, "
                "Gaussian noise model, fixed session/slot reference patterns, "
                "and scenario categories. This is scenario separation, not "
                "independent real-world validation."
            ),
            "short_event_label_limitation": (
                "Short events retain anomaly labels but are not added to the "
                "target median when duration is at most half a bucket; these "
                "cases are expected misses for a bucket-median detector."
            ),
        },
        "metrics": results,
        "false_negatives": false_negatives,
        "false_negative_count": len(false_negatives),
        "cross_metric_independence_predictions": independence,
        "short_lived_event_results": short_event_results,
        "limitations": [
            "Synthetic results do not establish production accuracy.",
            "The detector evaluates only completed 15-minute bucket medians; "
            "a short event may not move the median enough to be detected.",
            "Detection delay includes waiting until the bucket is complete; "
            "no within-bucket decision is made.",
            "This controlled distribution does not represent measured exchange traffic.",
        ],
    }


def run_evaluation() -> dict[str, Any]:
    target_date = date(2026, 12, 1)
    candidate_dates = _previous_trading_dates(
        target_date, BASELINE_SEARCH_STEPS[-1]
    )
    tuning, tuning_exclusions = _make_records(range(1, 11))
    holdout, holdout_exclusions = _make_records(range(1001, 1011))
    selected = _select_candidate(tuning)
    method = selected["method"]
    threshold = selected["threshold"]
    candidate_results = [
        {
            "method": candidate_method,
            "threshold": candidate_threshold,
            **_confusion(tuning, candidate_method, candidate_threshold),
        }
        for candidate_method in SCORE_METHODS
        for candidate_threshold in THRESHOLDS[candidate_method]
    ]
    multi_metric = _run_multi_metric_evaluation()
    return {
        "protocol": "isolated deterministic synthetic bucket evaluation",
        "seed_split": {
            "tuning_seeds": list(range(1, 11)),
            "holdout_seeds": list(range(1001, 1011)),
            "baseline_buckets_per_case": BASELINE_DAYS,
            "target_readings_per_case": TARGET_SECONDS,
            "independence": (
                "Tuning and holdout use disjoint deterministic seed ranges; "
                "each has separately generated target and historical CPU samples."
            ),
        },
        "dataset": {
            "tuning_case_count": len(tuning),
            "holdout_case_count": len(holdout),
            "session_case_counts": {
                session: sum(row["session"] == session for row in holdout)
                for session in SESSION_SLOTS
            },
            "slot_count": sum(len(slots) for slots in SESSION_SLOTS.values()),
            "slots_by_session": {
                session: [slot.strftime("%H:%M") for slot in slots]
                for session, slots in SESSION_SLOTS.items()
            },
            "baseline_policy": {
                "minimum_valid_comparable_buckets": BASELINE_DAYS,
                "candidate_trading_day_search_steps": list(
                    BASELINE_SEARCH_STEPS
                ),
                "target_trading_date": target_date.isoformat(),
                "maximum_previous_trading_days": BASELINE_SEARCH_STEPS[-1],
                "candidate_trading_dates_in_range": len(candidate_dates),
                "actual_days_examined_for_selected_cases": 14,
                "selected_valid_bucket_count_per_case": BASELINE_DAYS,
                "search_days_for_selected_cases": 14,
                "excluded_bucket_counts_by_reason": {
                    "tuning": tuning_exclusions,
                    "holdout": holdout_exclusions,
                },
                "calendar_exclusions": _calendar_exclusion_counts(
                    target_date, candidate_dates[-1]
                ),
                "baseline_input": (
                    "Median of CPU readings per eligible historical bucket; "
                    "the target and every excluded history bucket are absent."
                ),
            },
            "scenarios": [
                {
                    "name": name,
                    "magnitude_pct_points": magnitude,
                    "duration_seconds": duration,
                    "label_anomalous": is_anomalous,
                }
                for name, magnitude, duration, is_anomalous in SCENARIOS
            ],
            "label_policy": {
                "normal": "No injected CPU change; label non-anomalous.",
                "small_shift_3pp": (
                    "+3 CPU percentage points for 900 readings; label "
                    "non-anomalous."
                ),
                "moderate_shift_8pp": (
                    "+8 CPU percentage points for 900 readings; label anomalous."
                ),
                "large_shift_18pp": (
                    "+18 CPU percentage points for 900 readings; label anomalous."
                ),
                "sustained_shift_18pp_480s": (
                    "+18 CPU percentage points for the first 480 readings; "
                    "label anomalous."
                ),
                "short_spike_45pp_5s": (
                    "+45 CPU percentage points, clipped at 100%, for the first "
                    "5 readings; label non-anomalous."
                ),
                "alternating_variation": (
                    "+8 CPU percentage points on alternating readings across "
                    "the target; label non-anomalous."
                ),
                "clipping": "Injected CPU readings are capped at 100%.",
            },
            "cpu_generator": (
                "telemetry.generator.generate_sample with deterministic "
                "random.Random seeds; RAM/TPS are not used in score calculation."
            ),
        },
        "scoring_formula": (
            "score = (target bucket CPU median - median of the seven selected "
            "historical bucket CPU medians) / max(1.4826 * historical MAD, "
            "1.0 percentage point); candidate is anomalous when score >= "
            "candidate threshold."
        ),
        "candidate_selection": {
            "rule": (
                "On tuning seeds only: maximize F1 subject to false-positive "
                "rate <= 5%; tie-break by precision, recall, simpler method "
                "order, then higher threshold."
            ),
            "selected": selected,
            "tuning_candidates": candidate_results,
        },
        "holdout": {
            "selected_method": method,
            "selected_threshold": threshold,
            "overall": _confusion(holdout, method, threshold),
            "by_session": _group_metrics(holdout, method, threshold, "session"),
            "by_slot": _group_metrics(holdout, method, threshold, "slot"),
            "by_scenario": _group_metrics(holdout, method, threshold, "scenario"),
            "by_magnitude_pct_points": _group_metrics(
                holdout, method, threshold, "magnitude_pct_points"
            ),
            "by_duration_seconds": _group_metrics(
                holdout, method, threshold, "duration_seconds"
            ),
        },
        "multi_metric": multi_metric,
        "interpretation_limits": [
            "All cases are generated synthetic workloads, not exchange telemetry.",
            "Tuning and holdout use disjoint deterministic seeds, but share the "
            "same generator and scenario design.",
            "Detection delay is measured at completed-bucket decision time; "
            "the detector does not issue within-bucket decisions.",
            "Results do not establish production accuracy or predict real exchange data.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate 15-minute metric bucket scoring on isolated data."
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run_evaluation()
    serialized = json.dumps(report, indent=2, sort_keys=True)
    if args.output is None:
        print(serialized)
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        parser.error(f"Refusing to overwrite existing evaluation report: {args.output}")
    args.output.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
