"""Reproducible, synthetic evaluation of the adaptive CPU detector."""

from collections import defaultdict, deque
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import random
import statistics
from typing import Any

from telemetry.config import parse_market_sessions
from telemetry.detector import (
    BASELINE_WINDOW_SIZE,
    MAD_THRESHOLD_MULTIPLIER,
    MINIMUM_THRESHOLD_PCT,
    CpuAnomalyDetector,
    build_reference_baselines,
)
from telemetry.generator import TelemetrySample, generate_sample
from telemetry.market_calendar_2026 import market_calendar_2026_dates
from telemetry.storage import ALERT_RECOVERY_SAMPLES
from zoneinfo import ZoneInfo

SESSIONS = parse_market_sessions("09:15-15:30")
REFERENCE_END = datetime(2026, 11, 2, tzinfo=timezone.utc)
SEED = 21027
NORMAL_SAMPLES_PER_CONTEXT = 500
ANOMALY_MAGNITUDES = (5.0, 15.0, 30.0)
ANOMALY_DURATIONS = (1, 20)
CONTEXT_ANCHORS = {
    "weekday_opening": datetime(2026, 10, 26, 3, 45, tzinfo=timezone.utc),
    "weekday_midday": datetime(2026, 10, 26, 7, 0, tzinfo=timezone.utc),
    "weekday_closing": datetime(2026, 10, 26, 9, 30, tzinfo=timezone.utc),
    "weekday_off_session": datetime(2026, 10, 26, 2, 30, tzinfo=timezone.utc),
    "saturday": datetime(2026, 10, 31, 4, 30, tzinfo=timezone.utc),
    "sunday": datetime(2026, 11, 1, 4, 30, tzinfo=timezone.utc),
}
CONTEXT_SEED_OFFSETS = {
    context: 100_003 * (index + 1)
    for index, context in enumerate(CONTEXT_ANCHORS)
}
BASELINE_CONTEXTS = {
    "weekday_opening": "weekday_market_opening",
    "weekday_midday": "weekday_market_midday",
    "weekday_closing": "weekday_market_closing",
    "weekday_off_session": "weekday_off_session",
    "saturday": "weekend",
    "sunday": "weekend",
}
MARKET_PROFILE_WINDOWS = {
    "weekday_opening": (9 * 60 + 15, 10 * 60),
    "weekday_midday": (12 * 60 + 30, 14 * 60),
    "weekday_closing": (14 * 60 + 30, 15 * 60 + 30),
}
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")


def _new_detector() -> CpuAnomalyDetector:
    return CpuAnomalyDetector(
        build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    )


def _sample(
    context_name: str,
    index: int,
    *,
    cpu: float | None = None,
    injected: bool = False,
    seed: int = SEED,
) -> TelemetrySample:
    timestamp = CONTEXT_ANCHORS[context_name] + timedelta(seconds=index)
    sample = generate_sample(
        timestamp,
        SESSIONS,
        rng=random.Random(seed + CONTEXT_SEED_OFFSETS[context_name] + index),
    )
    return replace(
        sample,
        cpu_utilization_pct=(
            sample.cpu_utilization_pct if cpu is None else round(cpu, 2)
        ),
        workload_context={
            **sample.workload_context,
            "anomaly_injected": injected,
        },
    )


def _record_normal(
    detector: CpuAnomalyDetector, sample: TelemetrySample
) -> tuple[bool, float | None]:
    result = detector.evaluate(sample)
    if not result.is_anomaly:
        detector.update_baseline(sample, result)
    return result.is_anomaly, result.expected_cpu_pct


def _count_alert_groups(flags: list[bool]) -> int:
    groups = 0
    active = False
    normal_streak = 0
    for is_anomaly in flags:
        if is_anomaly:
            if not active:
                groups += 1
            active = True
            normal_streak = 0
        elif active:
            normal_streak += 1
            if normal_streak >= ALERT_RECOVERY_SAMPLES:
                active = False
                normal_streak = 0
    return groups


def _normal_evaluation(seed: int = SEED) -> dict[str, Any]:
    totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"samples": 0, "false_positives": 0}
    )
    for context_name in CONTEXT_ANCHORS:
        detector = _new_detector()
        for index in range(NORMAL_SAMPLES_PER_CONTEXT):
            sample = _sample(context_name, index, seed=seed)
            is_anomaly, _ = _record_normal(detector, sample)
            totals[context_name]["samples"] += 1
            totals[context_name]["false_positives"] += int(is_anomaly)

    total_samples = sum(result["samples"] for result in totals.values())
    false_positives = sum(result["false_positives"] for result in totals.values())
    return {
        "samples": total_samples,
        "false_positives": false_positives,
        "false_positive_rate": false_positives / total_samples,
        "per_context": {
            context: {
                **result,
                "false_positive_rate": (
                    result["false_positives"] / result["samples"]
                ),
            }
            for context, result in totals.items()
        },
    }


def _incident_evaluation(seed: int = SEED) -> list[dict[str, Any]]:
    reports = []
    for magnitude in ANOMALY_MAGNITUDES:
        for duration in ANOMALY_DURATIONS:
            incidents_detected = 0
            sample_anomalies = 0
            incident_delays: list[int] = []
            duplicate_alerts = 0
            grouped_alerts = 0
            actual_magnitudes = []
            by_context: dict[str, dict[str, Any]] = {}
            for context_name in CONTEXT_ANCHORS:
                detector = _new_detector()
                context_key = BASELINE_CONTEXTS[context_name]
                median = statistics.median(
                    detector.export_state()[context_key]
                )
                incident_cpu = min(100.0, median + magnitude)
                actual_magnitudes.append(incident_cpu - median)
                for offset in range(12):
                    warmup_sample = _sample(
                        context_name,
                        NORMAL_SAMPLES_PER_CONTEXT - 12 + offset,
                        seed=seed,
                    )
                    warmup_result = detector.evaluate(warmup_sample)
                    if not warmup_result.is_anomaly:
                        detector.update_baseline(warmup_sample, warmup_result)
                flags = []
                for offset in range(duration):
                    sample = _sample(
                        context_name,
                        NORMAL_SAMPLES_PER_CONTEXT + offset,
                        cpu=incident_cpu,
                        injected=True,
                        seed=seed,
                    )
                    result = detector.evaluate(sample)
                    flags.append(result.is_anomaly)
                    sample_anomalies += int(result.is_anomaly)
                detected_offsets = [
                    offset for offset, detected in enumerate(flags) if detected
                ]
                context_alert_groups = _count_alert_groups(flags)
                grouped_alerts += context_alert_groups
                if detected_offsets:
                    incidents_detected += 1
                    incident_delays.append(detected_offsets[0])
                    duplicate_alerts += max(0, len(detected_offsets) - 1)
                by_context[context_name] = {
                    "actual_cpu_deviation_pct": round(incident_cpu - median, 2),
                    "detected_samples": len(detected_offsets),
                    "detected_incident": bool(detected_offsets),
                    "detection_delay_samples": (
                        detected_offsets[0] if detected_offsets else None
                    ),
                    "duplicate_alerts": max(0, len(detected_offsets) - 1),
                    "grouped_alerts": context_alert_groups,
                }

            incident_count = len(CONTEXT_ANCHORS)
            sample_count = incident_count * duration
            reports.append(
                {
                    "requested_cpu_deviation_pct": magnitude,
                    "actual_cpu_deviation_min_pct": round(min(actual_magnitudes), 2),
                    "actual_cpu_deviation_max_pct": round(max(actual_magnitudes), 2),
                    "duration_samples": duration,
                    "injected_incidents": incident_count,
                    "detected_incidents": incidents_detected,
                    "missed_incidents": incident_count - incidents_detected,
                    "incident_detection_rate": incidents_detected / incident_count,
                    "incident_sample_count": sample_count,
                    "detected_anomalous_samples": sample_anomalies,
                    "sample_detection_rate": sample_anomalies / sample_count,
                    "mean_detection_delay_samples": (
                        statistics.mean(incident_delays)
                        if incident_delays
                        else None
                    ),
                    "mean_detection_delay_seconds": (
                        statistics.mean(incident_delays)
                        if incident_delays
                        else None
                    ),
                    "duplicate_alerts": duplicate_alerts,
                    "grouped_alerts": grouped_alerts,
                    "suppressed_repeat_alerts": sample_anomalies - grouped_alerts,
                    "per_context": by_context,
                }
            )
    return reports


def _transition_evaluation(seed: int = SEED) -> dict[str, Any]:
    transitions = (
        ("weekday_off_session", 0),
        ("weekday_opening", 100),
        ("weekday_midday", 200),
        ("weekday_closing", 300),
        ("weekday_off_session", 400),
        ("saturday", 500),
        ("sunday", 600),
    )
    detector = _new_detector()
    alerts_by_context: dict[str, int] = defaultdict(int)
    max_streak = 0
    current_streak = 0
    samples = 0
    for context_name, starting_index in transitions:
        for offset in range(100):
            sample = _sample(context_name, starting_index + offset, seed=seed)
            is_anomaly, _ = _record_normal(detector, sample)
            samples += 1
            if is_anomaly:
                alerts_by_context[context_name] += 1
                current_streak += 1
                max_streak = max(max_streak, current_streak)
            else:
                current_streak = 0
    return {
        "normal_samples": samples,
        "false_positives": sum(alerts_by_context.values()),
        "false_alerts_by_context": dict(alerts_by_context),
        "maximum_consecutive_false_alerts": max_streak,
    }


def _gradual_evaluation(seed: int = SEED) -> dict[str, Any]:
    context_name = "weekday_midday"
    detector = _new_detector()
    profile = BASELINE_CONTEXTS[context_name]
    baseline = detector.export_state()[profile]
    start_cpu = statistics.median(baseline)
    flags = []
    first_alert = None
    for index in range(60):
        cpu = start_cpu + 0.5 * (index + 1)
        sample = _sample(
            context_name,
            index,
            cpu=cpu,
            seed=seed,
        )
        result = detector.evaluate(sample)
        flags.append(result.is_anomaly)
        if result.is_anomaly and first_alert is None:
            first_alert = index
        if not result.is_anomaly:
            detector.update_baseline(sample, result)

    final_baseline = detector.export_state()[profile]
    final_median = statistics.median(final_baseline)
    return {
        "context": context_name,
        "samples": len(flags),
        "injected": False,
        "cpu_increase_points": 30.0,
        "flagged_samples": sum(flags),
        "first_detection_delay_samples": first_alert,
        "first_detection_delay_seconds": first_alert,
        "initial_baseline_median_pct": start_cpu,
        "final_baseline_median_pct": final_median,
        "baseline_shift_pct": final_median - start_cpu,
    }


def _gradual_slope_evaluation(seed: int = SEED) -> dict[str, dict[str, Any]]:
    reports = {}
    for slope in (0.1, 0.25, 0.5, 1.0):
        context_name = "weekday_midday"
        detector = _new_detector()
        profile = BASELINE_CONTEXTS[context_name]
        initial_median = statistics.median(detector.export_state()[profile])
        flags = []
        first_alert = None
        for index in range(120):
            cpu = min(100.0, initial_median + slope * (index + 1))
            sample = _sample(context_name, index, cpu=cpu, seed=seed)
            result = detector.evaluate(sample)
            flags.append(result.is_anomaly)
            if result.is_anomaly and first_alert is None:
                first_alert = index
            if not result.is_anomaly:
                detector.update_baseline(sample, result)
        final_median = statistics.median(detector.export_state()[profile])
        reports[str(slope)] = {
            "samples": len(flags),
            "cpu_slope_points_per_second": slope,
            "flagged_samples": sum(flags),
            "first_detection_delay_samples": first_alert,
            "first_detection_delay_seconds": first_alert,
            "baseline_shift_pct": final_median - initial_median,
        }
    return reports


def _market_profile_evaluation(seeds: tuple[int, ...]) -> dict[str, Any]:
    phase_contexts = {
        "weekday_opening": "weekday_market_opening",
        "weekday_midday": "weekday_market_midday",
        "weekday_closing": "weekday_market_closing",
    }
    reference = build_reference_baselines(SESSIONS, end_time=REFERENCE_END)
    values_by_profile = {
        profile: reference[context]
        for profile, context in phase_contexts.items()
    }
    reference_end = reference.reference_end_utc
    reference_start = reference.reference_start_utc
    timestamp = reference_start
    step = timedelta(minutes=15)
    reference_rng = random.Random(20261030)
    shared_values: list[float] = []
    calendar = market_calendar_2026_dates()
    while timestamp < reference_end:
        local_time = timestamp.astimezone(INDIA_TIMEZONE)
        sample = generate_sample(
            timestamp,
            SESSIONS,
            rng=reference_rng,
        )
        if calendar.get(local_time.date()) is True:
            if sample.workload_context.get("workload_profile") == (
                "weekday_market_session"
            ):
                shared_values.append(sample.cpu_utilization_pct)
        timestamp += step

    profile_models = {}
    for profile, context in phase_contexts.items():
        values = values_by_profile[profile]
        median = statistics.median(values)
        mad = statistics.median(abs(value - median) for value in values)
        profile_models[profile] = {
            "reference_samples": reference.observation_counts[context],
            "scoring_samples": len(values),
            "expected_cpu_pct": median,
            "mad_pct": mad,
            "threshold_pct": max(
                MAD_THRESHOLD_MULTIPLIER * mad, MINIMUM_THRESHOLD_PCT
            ),
        }

    normal_false_positives = {profile: 0 for profile in MARKET_PROFILE_WINDOWS}
    normal_counts = {profile: 0 for profile in MARKET_PROFILE_WINDOWS}
    incident_totals: dict[tuple[float, int], dict[str, int]] = {
        (magnitude, duration): {"incidents": 0, "samples": 0, "detected": 0}
        for magnitude in ANOMALY_MAGNITUDES
        for duration in ANOMALY_DURATIONS
    }
    for seed in seeds:
        for profile, context in phase_contexts.items():
            detector = _new_detector()
            for index in range(NORMAL_SAMPLES_PER_CONTEXT):
                sample = _sample(profile, index, seed=seed)
                result = detector.evaluate(sample)
                normal_counts[profile] += 1
                normal_false_positives[profile] += int(result.is_anomaly)
                if not result.is_anomaly:
                    detector.update_baseline(sample, result)

            for magnitude in ANOMALY_MAGNITUDES:
                for duration in ANOMALY_DURATIONS:
                    key = (magnitude, duration)
                    result = incident_totals[key]
                    result["incidents"] += 1
                    result["samples"] += duration
                    incident_detector = _new_detector()
                    baseline_median = statistics.median(
                        incident_detector.export_state()[context]
                    )
                    incident_cpu = min(100.0, baseline_median + magnitude)
                    for offset in range(12):
                        warmup = _sample(
                            profile,
                            NORMAL_SAMPLES_PER_CONTEXT - 12 + offset,
                            seed=seed,
                        )
                        warmup_result = incident_detector.evaluate(warmup)
                        if not warmup_result.is_anomaly:
                            incident_detector.update_baseline(warmup, warmup_result)
                    flagged_samples = 0
                    detected_incidents = False
                    for offset in range(duration):
                        sample = _sample(
                            profile,
                            NORMAL_SAMPLES_PER_CONTEXT + offset,
                            cpu=incident_cpu,
                            injected=True,
                            seed=seed,
                        )
                        detection = incident_detector.evaluate(sample)
                        flagged_samples += int(detection.is_anomaly)
                        detected_incidents = (
                            detected_incidents or detection.is_anomaly
                        )
                    result["detected"] += flagged_samples
                    result.setdefault("detected_incidents", 0)
                    result["detected_incidents"] += int(detected_incidents)

    shared_scoring_values = list(
        deque(shared_values, maxlen=BASELINE_WINDOW_SIZE)
    )
    shared_median = statistics.median(shared_scoring_values)
    shared_mad = statistics.median(
        abs(value - shared_median) for value in shared_scoring_values
    )
    return {
        "reference_period_days": 56,
        "shared_profile": {
            "reference_samples": len(shared_values),
            "scoring_samples": len(shared_scoring_values),
            "expected_cpu_pct": shared_median,
            "mad_pct": shared_mad,
            "threshold_pct": max(
                MAD_THRESHOLD_MULTIPLIER * shared_mad,
                MINIMUM_THRESHOLD_PCT,
            ),
        },
        "separate_profiles": profile_models,
        "normal_false_positives": normal_false_positives,
        "normal_samples": normal_counts,
        "incident_detection": {
            f"+{magnitude:g}_x_{duration}": {
                **result,
                "sample_detection_rate": result["detected"] / result["samples"],
                "incident_detection_rate": (
                    result["detected_incidents"] / result["incidents"]
                ),
            }
            for (magnitude, duration), result in incident_totals.items()
        },
    }


def run_evaluation(seed: int = SEED) -> dict[str, Any]:
    return {
        "synthetic_only": True,
        "seed": seed,
        "reference_end_utc": REFERENCE_END.isoformat(),
        "reference_period_days": 56,
        "normal_samples_per_context": NORMAL_SAMPLES_PER_CONTEXT,
        "normal": _normal_evaluation(seed),
        "incidents": _incident_evaluation(seed),
        "transitions": _transition_evaluation(seed),
        "gradual_change": _gradual_evaluation(seed),
        "gradual_slopes": _gradual_slope_evaluation(seed),
        "market_profile_comparison": _market_profile_evaluation((seed,)),
    }


def run_multi_seed_evaluation(
    seeds: tuple[int, ...] = (21027, 21028, 21029, 21030, 21031),
) -> dict[str, Any]:
    reports = [run_evaluation(seed) for seed in seeds]
    normal_samples = sum(report["normal"]["samples"] for report in reports)
    false_positives = sum(
        report["normal"]["false_positives"] for report in reports
    )
    contexts = {
        context: {
            "samples": sum(
                report["normal"]["per_context"][context]["samples"]
                for report in reports
            ),
            "false_positives": sum(
                report["normal"]["per_context"][context]["false_positives"]
                for report in reports
            ),
        }
        for context in CONTEXT_ANCHORS
    }
    for result in contexts.values():
        result["false_positive_rate"] = (
            result["false_positives"] / result["samples"]
        )
    return {
        "seeds": seeds,
        "normal": {
            "samples": normal_samples,
            "false_positives": false_positives,
            "false_positive_rate": false_positives / normal_samples,
            "per_context": contexts,
        },
        "per_seed": [
            {
                "seed": report["seed"],
                "normal_false_positives": report["normal"]["false_positives"],
                "normal_samples": report["normal"]["samples"],
                "incidents": report["incidents"],
                "transitions": report["transitions"],
                "gradual_change": report["gradual_change"],
            }
            for report in reports
        ],
        "market_profile_comparison": _market_profile_evaluation(seeds),
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "primary_seed": run_evaluation(),
                "multi_seed": run_multi_seed_evaluation(),
            },
            indent=2,
            sort_keys=True,
        )
    )
