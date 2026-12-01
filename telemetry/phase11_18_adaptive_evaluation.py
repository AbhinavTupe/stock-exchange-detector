"""Time-ordered synthetic development and frozen-holdout evaluation."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import csv
import json
import math
import random
import statistics
from pathlib import Path
from typing import Any

from telemetry.experimental_shadow import METRICS
from telemetry.phase11_18_detector import (
    PHASE11_18_CONFIG,
    _median_and_scale,
    calculate_workload_adjustment,
    score_rolling_minutes,
)

LABEL_OVERLAP_SECONDS = 5
DECISION_STRIDE_SECONDS = PHASE11_18_CONFIG.cadence_seconds
SCORE_THRESHOLD = PHASE11_18_CONFIG.live_score_threshold
HISTORY_DAYS = 70
DEVELOPMENT_DAYS = 10
TEST_DAYS = 10
GAIN_CANDIDATES = (0.25, 0.5, 1.0)
SESSION_SLOTS = (
    ("opening", "09:15"),
    ("opening", "09:30"),
    ("active_trading", "10:00"),
    ("active_trading", "12:00"),
    ("closing", "14:30"),
    ("closing", "14:45"),
)
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")


@dataclass
class SyntheticBucket:
    trading_date: date
    session_phase: str
    slot_start_local: str
    load_factor: float
    values: dict[str, list[float | None]]
    labels: dict[str, list[bool]]
    intervals: dict[str, tuple[int, int]]
    scenario: str
    clean: bool = True


SCENARIOS: tuple[tuple[str, str | None, str], ...] = (
    ("high_cpu", "cpu", "high"),
    ("low_cpu", "cpu", "low"),
    ("high_ram", "ram", "high"),
    ("low_ram", "ram", "low"),
    ("high_tps", "tps", "high"),
    ("low_tps", "tps", "low"),
    ("spike_cpu", "cpu", "spike"),
    ("spike_ram", "ram", "spike"),
    ("spike_tps", "tps", "spike"),
    ("sustained_cpu", "cpu", "sustained"),
    ("sustained_ram", "ram", "sustained"),
    ("sustained_tps", "tps", "sustained"),
    ("slow_drift_cpu", "cpu", "drift"),
    ("slow_drift_ram", "ram", "drift"),
    ("slow_drift_tps", "tps", "drift"),
    ("normal_peak", None, "peak"),
    ("legitimate_load_change", None, "transition"),
    ("sample_gap", "cpu", "gap"),
)


@dataclass
class DevelopmentProtocol:
    seed: int
    history: list[SyntheticBucket]
    development: list[SyntheticBucket]
    selected_gain: float
    report: dict[str, Any]


def _weekdays(start: date, count: int) -> list[date]:
    result: list[date] = []
    current = start
    while len(result) < count:
        if current.weekday() < 5:
            result.append(current)
        current += timedelta(days=1)
    return result


def _daily_load(index: int, weekday: int) -> float:
    cycle = math.sin(index * 1.71) * 0.11 + math.cos(index * 0.43) * 0.07
    weekday_effect = (weekday - 2) * 0.018
    return 1.0 + cycle + weekday_effect


def _base_bucket(
    trading_date: date,
    day_index: int,
    slot_index: int,
    session_phase: str,
    rng: random.Random,
) -> dict[str, list[float]]:
    load = _daily_load(day_index * len(SESSION_SLOTS) + slot_index, trading_date.weekday())
    cpu_base, ram_base, tps_base = {
        "opening": (53.0, 61.0, 3100.0),
        "active_trading": (48.0, 57.0, 2450.0),
        "closing": (66.0, 64.0, 4300.0),
    }[session_phase]
    values: dict[str, list[float]] = {metric: [] for metric in METRICS}
    for second in range(PHASE11_18_CONFIG.bucket_seconds):
        curve = math.sin(2 * math.pi * second / PHASE11_18_CONFIG.bucket_seconds)
        intraday_load = load + 0.08 * curve
        values["cpu"].append(
            min(100.0, max(0.0, cpu_base + 13.0 * (intraday_load - 1) + 2.5 * curve + rng.gauss(0, 0.3)))
        )
        values["ram"].append(
            min(100.0, max(0.0, ram_base + 8.0 * (intraday_load - 1) + 1.2 * curve + rng.gauss(0, 0.2)))
        )
        values["tps"].append(
            max(0.0, tps_base + 950.0 * (intraday_load - 1) + 250.0 * curve + rng.gauss(0, 25))
        )
    return values


def _make_bucket(
    trading_date: date,
    day_index: int,
    slot_index: int,
    session_phase: str,
    slot_start_local: str,
    rng: random.Random,
    scenario: tuple[str, str | None, str] | None = None,
    *,
    contaminated: bool = False,
) -> SyntheticBucket:
    values = _base_bucket(
        trading_date, day_index, slot_index, session_phase, rng
    )
    labels = {
        metric: [False] * PHASE11_18_CONFIG.bucket_seconds
        for metric in METRICS
    }
    intervals: dict[str, tuple[int, int]] = {}
    name = "clean_history" if scenario is None else scenario[0]
    metric, kind = (None, "normal") if scenario is None else (scenario[1], scenario[2])

    if kind == "peak":
        for second in range(330, 510):
            envelope = math.sin(math.pi * (second - 330) / 180)
            values["cpu"][second] += 4.0 * envelope
            values["ram"][second] += 2.5 * envelope
            values["tps"][second] += 420.0 * envelope
    elif kind == "transition":
        for second in range(300, PHASE11_18_CONFIG.bucket_seconds):
            values["cpu"][second] += 0.5
            values["ram"][second] += 0.4
            values["tps"][second] += 80.0
    elif kind == "gap":
        values["cpu"][450] = None
    elif metric is not None and kind in ("high", "low", "spike", "sustained", "drift"):
        start = 300
        duration = (
            5 if kind == "spike"
            else 540 if kind == "drift"
            else 420 if kind == "sustained"
            else 120
        )
        end = start + duration
        amplitude = {"cpu": 15.0, "ram": 10.0, "tps": 1100.0}[metric]
        if kind == "spike":
            amplitude *= 5
        if kind == "sustained":
            amplitude *= 1.2
        direction = -1.0 if kind == "low" else 1.0
        for second in range(start, end):
            ramp = (second - start + 1) / duration if kind == "drift" else 1.0
            values[metric][second] = max(
                0.0,
                float(values[metric][second]) + direction * amplitude * ramp,
            )
            labels[metric][second] = True
        intervals[metric] = (start, end)

    load_factor = _daily_load(
        day_index * len(SESSION_SLOTS) + slot_index,
        trading_date.weekday(),
    )
    return SyntheticBucket(
        trading_date=trading_date,
        session_phase=session_phase,
        slot_start_local=slot_start_local,
        load_factor=load_factor,
        values=values,
        labels=labels,
        intervals=intervals,
        scenario=name,
        clean=not contaminated,
    )


def generate_development_history(
    *, seed: int = 111018, history_start: date = date(2025, 1, 6)
) -> tuple[list[SyntheticBucket], list[SyntheticBucket]]:
    """Generate reference history and development cases across all sessions."""
    rng = random.Random(seed)
    days = _weekdays(history_start, HISTORY_DAYS + DEVELOPMENT_DAYS)
    history_days = days[:HISTORY_DAYS]
    development_days = days[HISTORY_DAYS:]
    history: list[SyntheticBucket] = []
    development: list[SyntheticBucket] = []
    scenario_index = 0
    for day_index, trading_date in enumerate(history_days):
        for slot_index, (phase, slot) in enumerate(SESSION_SLOTS):
            contaminated = day_index in (18, 37, 56, 68) and slot_index == 0
            contamination = (
                ("contaminated_reference", "cpu", "sustained")
                if contaminated
                else None
            )
            history.append(
                _make_bucket(
                    trading_date,
                    day_index,
                    slot_index,
                    phase,
                    slot,
                    rng,
                    contamination,
                    contaminated=contaminated,
                )
            )
    for day_index, trading_date in enumerate(development_days, start=HISTORY_DAYS):
        for slot_index, (phase, slot) in enumerate(SESSION_SLOTS):
            development.append(
                _make_bucket(
                    trading_date,
                    day_index,
                    slot_index,
                    phase,
                    slot,
                    rng,
                    SCENARIOS[scenario_index % len(SCENARIOS)],
                )
            )
            scenario_index += 1
    return history, development


def generate_later_test_set(
    *,
    seed: int,
    test_start: date,
    development_end: date,
) -> list[SyntheticBucket]:
    """Generate only the later holdout after the freeze record is written."""
    test_days = _weekdays(test_start, TEST_DAYS)
    if test_days[0] <= development_end:
        raise ValueError("The test split must begin after the development split.")
    rng = random.Random(seed)
    result: list[SyntheticBucket] = []
    scenario_index = 0
    day_offset = HISTORY_DAYS + DEVELOPMENT_DAYS
    for local_index, trading_date in enumerate(test_days):
        day_index = day_offset + local_index
        for slot_index, (phase, slot) in enumerate(SESSION_SLOTS):
            result.append(
                _make_bucket(
                    trading_date,
                    day_index,
                    slot_index,
                    phase,
                    slot,
                    rng,
                    SCENARIOS[scenario_index % len(SCENARIOS)],
                )
            )
            scenario_index += 1
    return result


def _select_references(
    history: list[SyntheticBucket],
    target: SyntheticBucket,
    *,
    weekday_matching: bool,
) -> dict[str, Any]:
    matching = [
        item for item in history
        if item.clean
        and item.trading_date < target.trading_date
        and item.scenario == "clean_history"
        and item.session_phase == target.session_phase
        and item.slot_start_local == target.slot_start_local
    ]
    weekday = [
        item for item in matching
        if item.trading_date.weekday() == target.trading_date.weekday()
    ]
    fallback = None
    selected = matching
    if weekday_matching:
        if len(weekday) >= PHASE11_18_CONFIG.reference_count:
            selected = weekday
        else:
            fallback = "current_matching"
    selected = sorted(selected, key=lambda item: item.trading_date, reverse=True)[
        :PHASE11_18_CONFIG.reference_count
    ]
    ready = len(selected) == PHASE11_18_CONFIG.reference_count
    return {
        "references": {
            metric: [item.values[metric] for item in selected]
            for metric in METRICS
        } if ready else {metric: [] for metric in METRICS},
        "reference_dates": [item.trading_date.isoformat() for item in selected],
        "fallback": fallback,
        "ready": ready,
    }


def _metrics(tp: int, fp: int, tn: int, fn: int) -> dict[str, float | int]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall)
        if precision + recall else 0.0,
    }


def _new_statistics() -> dict[str, Any]:
    return {
        "counts": {"tp": 0, "fp": 0, "tn": 0, "fn": 0},
        "planned": 0,
        "scored": 0,
        "fallback": 0,
        "insufficient": 0,
        "metric_seconds": 0,
        "alert_episodes": 0,
        "false_alert_episodes": 0,
        "event_count": 0,
        "event_delays": [],
    }


def _record_confusion(stats: dict[str, Any], truth: bool, prediction: bool) -> None:
    stats["scored"] += 1
    if truth and prediction:
        stats["counts"]["tp"] += 1
    elif truth:
        stats["counts"]["fn"] += 1
    elif prediction:
        stats["counts"]["fp"] += 1
    else:
        stats["counts"]["tn"] += 1


def _summarize_statistics(stats: dict[str, Any]) -> dict[str, Any]:
    result = _metrics(**stats["counts"])
    planned = stats["planned"]
    result.update({
        "planned_decision_windows": planned,
        "scored_decision_windows": stats["scored"],
        "fallback_rate": stats["fallback"] / planned if planned else 0.0,
        "insufficient_data_rate": stats["insufficient"] / planned if planned else 0.0,
        "insufficient_decision_windows": stats["insufficient"],
        "alert_episodes": stats["alert_episodes"],
        "false_alert_episodes": stats["false_alert_episodes"],
        "false_alarms_per_metric_hour": (
            stats["false_alert_episodes"] / (stats["metric_seconds"] / 3600)
            if stats["metric_seconds"] else 0.0
        ),
        "event_count": stats["event_count"],
        "detected_events": len(stats["event_delays"]),
        "mean_detection_delay_seconds": (
            statistics.fmean(stats["event_delays"])
            if stats["event_delays"] else None
        ),
    })
    return result


def _new_workload_trace() -> dict[str, Any]:
    return {
        "workload_decisions": 0,
        "usable_history_decisions": 0,
        "activated_decisions": 0,
        "reason_counts": Counter(),
        "expected_before": [],
        "expected_after": [],
        "score_deltas": [],
    }


def _summarize_workload_trace(trace: dict[str, Any]) -> dict[str, Any]:
    decisions = trace["workload_decisions"]
    usable = trace["usable_history_decisions"]
    activated = trace["activated_decisions"]
    deltas = trace["score_deltas"]
    before = trace["expected_before"]
    after = trace["expected_after"]
    return {
        "workload_decisions": decisions,
        "usable_history_decisions": usable,
        "usable_history_rate": usable / decisions if decisions else 0.0,
        "activation_count": activated,
        "activation_rate": activated / decisions if decisions else 0.0,
        "activation_rate_when_history_usable": activated / usable if usable else 0.0,
        "freeze_and_warmup_reasons": dict(trace["reason_counts"]),
        "mean_expected_before_adjustment": statistics.fmean(before) if before else None,
        "mean_expected_after_adjustment": statistics.fmean(after) if after else None,
        "mean_absolute_expected_change": (
            statistics.fmean(abs(right - left) for left, right in zip(before, after, strict=True))
            if before else 0.0
        ),
        "mean_score_delta": statistics.fmean(deltas) if deltas else 0.0,
        "mean_absolute_score_delta": (
            statistics.fmean(abs(value) for value in deltas) if deltas else 0.0
        ),
        "score_changed_decisions": sum(abs(value) > 1e-12 for value in deltas),
    }


def _evaluate_mode(
    history: list[SyntheticBucket],
    targets: list[SyntheticBucket],
    mode: str,
    *,
    gain: float,
    include_decision_rows: bool = False,
    trace_workload: bool = False,
) -> dict[str, Any]:
    if mode not in ("current", "weekday-only", "workload-only", "combined"):
        raise ValueError(f"Unknown Phase 11.18 comparison mode: {mode}")
    use_weekday = mode in ("weekday-only", "combined")
    use_workload = mode in ("workload-only", "combined")
    if trace_workload and not use_workload:
        raise ValueError("Workload tracing requires a workload-adjustment mode.")
    global_stats = _new_statistics()
    grouped_stats: dict[tuple[str, str], dict[str, Any]] = defaultdict(_new_statistics)
    global_trace = _new_workload_trace()
    grouped_trace: dict[tuple[str, str], dict[str, Any]] = defaultdict(_new_workload_trace)
    decision_rows: list[dict[str, Any]] = []
    windows_per_bucket = (
        PHASE11_18_CONFIG.bucket_seconds - PHASE11_18_CONFIG.window_seconds
    ) // DECISION_STRIDE_SECONDS + 1

    for bucket in targets:
        reference_sets = {
            False: _select_references(history, bucket, weekday_matching=False),
            True: _select_references(history, bucket, weekday_matching=True),
        }
        selected = reference_sets[use_weekday]
        per_series_predictions: dict[str, list[tuple[int, bool, bool]]] = {}
        for metric in METRICS:
            stats = grouped_stats[(bucket.session_phase, metric)]
            predictions: list[tuple[int, bool, bool]] = []
            for item in (global_stats, stats):
                item["planned"] += windows_per_bucket
                if selected["ready"]:
                    item["metric_seconds"] += sum(
                        value is not None for value in bucket.values[metric]
                    )
                if selected["fallback"] is not None:
                    item["fallback"] += windows_per_bucket
            references = selected["references"][metric]
            for start in range(0, PHASE11_18_CONFIG.bucket_seconds - PHASE11_18_CONFIG.window_seconds + 1, DECISION_STRIDE_SECONDS):
                end = start + PHASE11_18_CONFIG.window_seconds
                truth = sum(bucket.labels[metric][start:end]) >= LABEL_OVERLAP_SECONDS
                missing_window = any(value is None for value in bucket.values[metric][start:end])
                if not selected["ready"] or missing_window:
                    for item in (global_stats, stats):
                        item["insufficient"] += 1
                    predictions.append((start, False, truth))
                    if include_decision_rows:
                        decision_rows.append({
                            "trading_date": bucket.trading_date.isoformat(),
                            "weekday": bucket.trading_date.strftime("%A"),
                            "session": bucket.session_phase,
                            "slot": bucket.slot_start_local,
                            "scenario": bucket.scenario,
                            "metric": metric,
                            "window_start_offset_seconds": start,
                            "mode": mode,
                            "config_version": (
                                PHASE11_18_CONFIG.version
                                if mode == "current"
                                else f"{PHASE11_18_CONFIG.version}+{PHASE11_18_CONFIG.adaptive_version}"
                            ),
                            "reference_dates": selected["reference_dates"],
                            "fallback": selected["fallback"],
                            "expected_before_adjustment": None,
                            "expected_after_adjustment": None,
                            "score": None,
                            "threshold": SCORE_THRESHOLD,
                            "status": "INSUFFICIENT_DATA",
                            "ground_truth": "ANOMALY" if truth else "NORMAL",
                            "explanation": "insufficient references or missing samples",
                        })
                    continue

                adjustments = None
                reasons = None
                adjustment: dict[str, Any] | None = None
                usable_history = False
                if use_workload:
                    history_start = start - PHASE11_18_CONFIG.workload_history_seconds
                    previous_values = (
                        bucket.values[metric][history_start:start]
                        if history_start >= 0
                        else []
                    )
                    usable_history = (
                        len(previous_values) == PHASE11_18_CONFIG.workload_history_seconds
                        and all(value is not None for value in previous_values)
                    )
                    if not usable_history:
                        adjustment = {
                            "expected_adjustment": 0.0,
                            "reason": "warm_up_or_invalid_history",
                        }
                    else:
                        previous_centers = []
                        previous_scales = []
                        for sample_offset in range(history_start, start):
                            center, scale = _median_and_scale(
                                [reference[sample_offset] for reference in references],
                                scale_floor=PHASE11_18_CONFIG.scale_floors[metric],
                            )
                            previous_centers.append(center)
                            previous_scales.append(scale)
                        expected_before, window_scale = _median_and_scale(
                            [
                                statistics.fmean(reference[start:end])
                                for reference in references
                            ],
                            scale_floor=PHASE11_18_CONFIG.scale_floors[metric],
                        )
                        adjustment = calculate_workload_adjustment(
                            metric,
                            expected=expected_before,
                            robust_scale=window_scale,
                            previous_values=[float(value) for value in previous_values],
                            previous_reference_centers=previous_centers,
                            previous_reference_scales=previous_scales,
                            gain=gain,
                        )
                    adjustments = [adjustment["expected_adjustment"]] * PHASE11_18_CONFIG.window_seconds
                    reasons = [adjustment["reason"]] * PHASE11_18_CONFIG.window_seconds

                result = score_rolling_minutes(
                    [float(value) for value in bucket.values[metric][start:end]],
                    [reference[start:end] for reference in references],
                    threshold=SCORE_THRESHOLD,
                    scale_floor=PHASE11_18_CONFIG.scale_floors[metric],
                    expected_adjustments=adjustments,
                    adjustment_reasons=reasons,
                )[0]
                predicted = result["status"] in ("HIGH_ANOMALY", "LOW_ANOMALY")
                for item in (global_stats, stats):
                    _record_confusion(item, truth, predicted)
                predictions.append((start, predicted, truth))

                if use_workload:
                    assert adjustment is not None
                    for trace in (global_trace, grouped_trace[(bucket.session_phase, metric)]):
                        trace["workload_decisions"] += 1
                        trace["usable_history_decisions"] += int(usable_history)
                        trace["activated_decisions"] += int(
                            adjustment["reason"] == "recent_workload_adjusted"
                        )
                        trace["reason_counts"][adjustment["reason"]] += 1
                        trace["expected_before"].append(
                            result.get("expected_before_adjustment", result["expected_mean"])
                        )
                        trace["expected_after"].append(
                            result.get("expected_after_adjustment", result["expected_mean"])
                        )
                        unadjusted_score = abs(
                            (result["target_mean"] - result.get(
                                "expected_before_adjustment", result["expected_mean"]
                            )) / result["robust_scale"]
                        )
                        trace["score_deltas"].append(result["score"] - unadjusted_score)

                if include_decision_rows:
                    decision_rows.append({
                        "trading_date": bucket.trading_date.isoformat(),
                        "weekday": bucket.trading_date.strftime("%A"),
                        "session": bucket.session_phase,
                        "slot": bucket.slot_start_local,
                        "scenario": bucket.scenario,
                        "metric": metric,
                        "window_start_offset_seconds": start,
                        "mode": mode,
                        "config_version": (
                            PHASE11_18_CONFIG.version
                            if mode == "current"
                            else f"{PHASE11_18_CONFIG.version}+{PHASE11_18_CONFIG.adaptive_version}"
                        ),
                        "reference_dates": selected["reference_dates"],
                        "fallback": selected["fallback"],
                        "expected_before_adjustment": result.get(
                            "expected_before_adjustment", result["expected_mean"]
                        ),
                        "expected_after_adjustment": result.get(
                            "expected_after_adjustment", result["expected_mean"]
                        ),
                        "score": result["score"],
                        "threshold": SCORE_THRESHOLD,
                        "status": result["status"],
                        "ground_truth": "ANOMALY" if truth else "NORMAL",
                        "explanation": (
                            f"fallback={selected['fallback'] or 'none'}; "
                            f"adjustment={adjustment['reason'] if adjustment else 'disabled'}; "
                            f"gain={gain:g}"
                        ),
                    })
            per_series_predictions[metric] = predictions

            alerts: list[list[tuple[int, bool, bool]]] = []
            for decision in (value for value in predictions if value[1]):
                if (
                    not alerts
                    or decision[0]
                    > alerts[-1][-1][0] + PHASE11_18_CONFIG.window_seconds
                ):
                    alerts.append([decision])
                else:
                    alerts[-1].append(decision)
            for item in (global_stats, stats):
                item["alert_episodes"] += len(alerts)
                item["false_alert_episodes"] += sum(
                    not any(decision[2] for decision in alert)
                    for alert in alerts
                )

        for metric, (event_start, _) in bucket.intervals.items():
            group = grouped_stats[(bucket.session_phase, metric)]
            global_stats["event_count"] += 1
            group["event_count"] += 1
            matches = [
                start
                for start, predicted, positive_window in per_series_predictions[metric]
                if positive_window and predicted
            ]
            if matches:
                delay = min(
                    start + PHASE11_18_CONFIG.window_seconds - event_start
                    for start in matches
                )
                global_stats["event_delays"].append(delay)
                group["event_delays"].append(delay)

    result = _summarize_statistics(global_stats)
    result["session_metric_results"] = {
        f"{session}/{metric}": _summarize_statistics(stats)
        for (session, metric), stats in sorted(grouped_stats.items())
    }
    if use_workload:
        result["workload_trace"] = _summarize_workload_trace(global_trace)
        result["session_metric_workload_trace"] = {
            f"{session}/{metric}": _summarize_workload_trace(trace)
            for (session, metric), trace in sorted(grouped_trace.items())
        }
    if include_decision_rows:
        result["decision_rows"] = decision_rows
    return result


def _dataset_coverage(buckets: list[SyntheticBucket]) -> dict[str, Any]:
    distinct_dates = sorted({bucket.trading_date for bucket in buckets})
    weekday_counts = Counter(day.strftime("%A") for day in distinct_dates)
    session_counts = Counter(bucket.session_phase for bucket in buckets)
    slot_counts = Counter(bucket.slot_start_local for bucket in buckets)
    session_slot_counts = Counter(
        f"{bucket.session_phase}/{bucket.slot_start_local}" for bucket in buckets
    )
    scenario_counts = Counter(bucket.scenario for bucket in buckets)
    loads = [bucket.load_factor for bucket in buckets]
    return {
        "bucket_count": len(buckets),
        "date_start": distinct_dates[0].isoformat() if distinct_dates else None,
        "date_end": distinct_dates[-1].isoformat() if distinct_dates else None,
        "weekday_dates": {
            day: weekday_counts.get(day, 0) for day in WEEKDAY_NAMES
        },
        "sessions": dict(session_counts),
        "slots": dict(slot_counts),
        "session_slot_buckets": dict(session_slot_counts),
        "scenario_buckets": dict(scenario_counts),
        "load_factor_min": min(loads) if loads else None,
        "load_factor_median": statistics.median(loads) if loads else None,
        "load_factor_max": max(loads) if loads else None,
        "clean_reference_buckets": sum(bucket.clean for bucket in buckets),
    }


def tune_development(
    *, seed: int = 111018, history_start: date = date(2025, 1, 6)
) -> DevelopmentProtocol:
    """Tune only on development data and return its trace and frozen gain."""
    history, development = generate_development_history(
        seed=seed, history_start=history_start
    )
    if not development or history[-1].trading_date >= development[0].trading_date:
        raise ValueError("Development split must follow all reference history.")
    tuning_results = {
        str(gain): _evaluate_mode(
            history, development, "combined", gain=gain
        )
        for gain in GAIN_CANDIDATES
    }
    selected_gain = max(
        GAIN_CANDIDATES,
        key=lambda gain: (
            tuning_results[str(gain)]["f1"],
            -tuning_results[str(gain)]["fp"],
            -gain,
        ),
    )
    trace = _evaluate_mode(
        history,
        development,
        "combined",
        gain=selected_gain,
        trace_workload=True,
    )
    report = {
        "seed": seed,
        "history": _dataset_coverage(history),
        "development": _dataset_coverage(development),
        "development_tuning": {
            "criterion": "combined F1; ties use fewer false-positive windows, then smaller gain",
            "gain_candidates": list(GAIN_CANDIDATES),
            "results": tuning_results,
            "selected_gain": selected_gain,
        },
        "workload_trace": trace["workload_trace"],
        "session_metric_workload_trace": trace["session_metric_workload_trace"],
        "evaluation_units": _evaluation_units(),
    }
    return DevelopmentProtocol(
        seed=seed,
        history=history,
        development=development,
        selected_gain=selected_gain,
        report=report,
    )


def _evaluation_units() -> dict[str, Any]:
    return {
        "confusion_matrix": "one metric x one rolling 60-second window, 15-second stride",
        "positive_window": f"at least {LABEL_OVERLAP_SECONDS}s overlap with injected interval",
        "alert_episode": (
            "fired decisions for one metric/bucket grouped while successive starts "
            "are at most 60s apart"
        ),
        "false_alarms_per_metric_hour": (
            "false alert episodes divided by scorable one-second metric observations / 3600"
        ),
        "detection_delay": "first positive-overlap decision end minus injected start",
        "score_threshold": SCORE_THRESHOLD,
        "weekday_load_assumption": (
            "factor = 1 + 0.11*sin(1.71*i) + 0.07*cos(0.43*i) "
            "+ 0.018*(weekday_index-2)"
        ),
        "within_bucket_load_assumption": "daily factor plus 0.08*sin(2*pi*second/900)",
        "workload_transition": (
            "normal step at second 300: CPU +0.5 points, RAM +0.4 points, TPS +80"
        ),
    }


def evaluate_frozen_test(
    history: list[SyntheticBucket],
    test: list[SyntheticBucket],
    *,
    gain: float,
    seed: int,
) -> dict[str, Any]:
    """Run the four frozen modes once without tuning or changing parameters."""
    if not test or not history or min(bucket.trading_date for bucket in test) <= max(
        bucket.trading_date for bucket in history
    ):
        raise ValueError("Test samples must be strictly later than reference history.")
    test_results = {
        mode: _evaluate_mode(
            history,
            test,
            mode,
            gain=gain,
            include_decision_rows=True,
        )
        for mode in ("current", "weekday-only", "workload-only", "combined")
    }
    return {
        "seed": seed,
        "gain": gain,
        "dataset": _dataset_coverage(test),
        "reference_history": _dataset_coverage(history),
        "test_results": test_results,
        "evaluation_units": _evaluation_units(),
    }


def write_adaptive_decisions_csv(
    result: dict[str, Any], output_path: str | Path
) -> Path:
    """Persist test decision metadata to a new file without overwriting."""
    rows = [
        row
        for mode_result in result["test_results"].values()
        for row in mode_result["decision_rows"]
    ]
    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite evaluation output: {output}")
    if rows:
        with output.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            for row in rows:
                writer.writerow({
                    **row,
                    "reference_dates": json.dumps(row["reference_dates"]),
                })
    return output
