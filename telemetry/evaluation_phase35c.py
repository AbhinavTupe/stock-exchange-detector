"""Isolated Phase 3.5C evaluation protocol; leaves the accepted detector intact."""

import argparse
import csv
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import random
import statistics
from typing import Any
from zoneinfo import ZoneInfo

from telemetry.config import SessionWindow, parse_market_sessions
from telemetry.detector import CpuAnomalyDetector, build_reference_baselines
from telemetry.evaluation import (
    ANOMALY_DURATIONS,
    ANOMALY_MAGNITUDES,
    CONTEXT_ANCHORS,
    CONTEXT_SEED_OFFSETS,
    NORMAL_SAMPLES_PER_CONTEXT,
    REFERENCE_END,
    BASELINE_CONTEXTS,
    run_multi_seed_evaluation,
)
from telemetry.generator import TelemetrySample, generate_sample

REPORT_VERSION = "phase3_5c_evaluation_v1"
DEFAULT_REPORT_PATH = Path("data/evaluations") / f"{REPORT_VERSION}.json"
DEFAULT_DATASET_PATH = Path("data/reference_v2/samples.csv")
LEGACY_SEEDS = (21027, 21028, 21029, 21030, 21031)
DEVELOPMENT_SEEDS = (350221, 350222, 350223)
HOLDOUT_SEEDS = (350224, 350225, 350226, 350227, 350228)
CANONICAL_SESSIONS = parse_market_sessions("09:15-15:30")
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
REPLAY_CUTOFF = datetime(
    2026, 10, 29, 12, 58, 17, tzinfo=INDIA_TIMEZONE
)
NORMAL_CONTEXTS = {
    "weekday_opening": "opening",
    "weekday_midday": "midday",
    "weekday_closing": "closing",
    "weekday_off_session": "weekday_off_session",
    "saturday": "weekend",
    "sunday": "weekend",
}
CHRONOLOGICAL_BOUNDARIES = (
    ("opening", datetime(2026, 10, 28, 9, 15, tzinfo=INDIA_TIMEZONE)),
    ("midday", datetime(2026, 10, 28, 10, 0, tzinfo=INDIA_TIMEZONE)),
    ("closing", datetime(2026, 10, 28, 14, 30, tzinfo=INDIA_TIMEZONE)),
    ("market_close", datetime(2026, 10, 28, 15, 30, tzinfo=INDIA_TIMEZONE)),
    ("weekend_start", datetime(2026, 10, 31, 0, 0, tzinfo=INDIA_TIMEZONE)),
    ("weekday_start", datetime(2026, 11, 2, 0, 0, tzinfo=INDIA_TIMEZONE)),
)


def _new_detector(
    sessions: tuple[SessionWindow, ...]
) -> CpuAnomalyDetector:
    return CpuAnomalyDetector(
        build_reference_baselines(sessions, end_time=REFERENCE_END)
    )


def _scenario_sample(
    context_name: str,
    index: int,
    seed: int,
    *,
    sessions: tuple[SessionWindow, ...],
    cpu: float | None = None,
    injected: bool = False,
) -> TelemetrySample:
    timestamp = CONTEXT_ANCHORS[context_name] + timedelta(seconds=index)
    sample = generate_sample(
        timestamp,
        sessions,
        rng=random.Random(seed + CONTEXT_SEED_OFFSETS[context_name] + index),
    )
    return replace(
        sample,
        cpu_utilization_pct=sample.cpu_utilization_pct if cpu is None else round(cpu, 2),
        workload_context={
            **sample.workload_context,
            "anomaly_injected": injected,
        },
    )


def _normal_scenarios(
    seeds: tuple[int, ...], sessions: tuple[SessionWindow, ...]
) -> dict[str, Any]:
    totals: dict[str, Counter[str]] = defaultdict(Counter)
    cpu_values: dict[str, list[float]] = defaultdict(list)
    for seed in seeds:
        for context_name, report_context in NORMAL_CONTEXTS.items():
            detector = _new_detector(sessions)
            for index in range(NORMAL_SAMPLES_PER_CONTEXT):
                sample = _scenario_sample(
                    context_name, index, seed, sessions=sessions
                )
                result = detector.evaluate(sample)
                totals[report_context]["samples"] += 1
                totals[report_context]["false_positives"] += int(result.is_anomaly)
                cpu_values[report_context].append(sample.cpu_utilization_pct)
                if not result.is_anomaly:
                    detector.update_baseline(sample, result)

    return {
        context: {
            **dict(totals[context]),
            "false_positive_rate": (
                totals[context]["false_positives"] / totals[context]["samples"]
            ),
            "cpu_mean_pct": round(statistics.mean(cpu_values[context]), 3),
            "cpu_median_pct": round(statistics.median(cpu_values[context]), 3),
        }
        for context in NORMAL_CONTEXTS.values()
    }


def _incident_scenarios(
    seeds: tuple[int, ...], sessions: tuple[SessionWindow, ...]
) -> dict[str, Any]:
    aggregates: dict[tuple[str, float, int], Counter[str]] = defaultdict(Counter)
    delays: dict[tuple[str, float, int], list[int]] = defaultdict(list)
    per_seed: dict[str, dict[str, Any]] = {}

    for seed in seeds:
        seed_results: dict[str, Any] = {}
        for context_name, report_context in NORMAL_CONTEXTS.items():
            for magnitude in ANOMALY_MAGNITUDES:
                for duration in ANOMALY_DURATIONS:
                    detector = _new_detector(sessions)
                    profile = BASELINE_CONTEXTS[context_name]
                    baseline_median = statistics.median(
                        detector.export_state()[profile]
                    )
                    incident_cpu = min(100.0, baseline_median + magnitude)
                    for offset in range(12):
                        warmup = _scenario_sample(
                            context_name,
                            NORMAL_SAMPLES_PER_CONTEXT - 12 + offset,
                            seed,
                            sessions=sessions,
                        )
                        warmup_result = detector.evaluate(warmup)
                        if not warmup_result.is_anomaly:
                            detector.update_baseline(warmup, warmup_result)
                    flags = []
                    for offset in range(duration):
                        sample = _scenario_sample(
                            context_name,
                            NORMAL_SAMPLES_PER_CONTEXT + offset,
                            seed,
                            sessions=sessions,
                            cpu=incident_cpu,
                            injected=True,
                        )
                        flags.append(detector.evaluate(sample).is_anomaly)

                    key = (report_context, magnitude, duration)
                    detected_offsets = [
                        offset for offset, flagged in enumerate(flags) if flagged
                    ]
                    aggregate = aggregates[key]
                    aggregate["incidents"] += 1
                    aggregate["detected_incidents"] += int(bool(detected_offsets))
                    aggregate["incident_samples"] += duration
                    aggregate["detected_samples"] += len(detected_offsets)
                    if detected_offsets:
                        delays[key].append(detected_offsets[0])

                    seed_results.setdefault(report_context, {}).setdefault(
                        f"+{magnitude:g}_x_{duration}", []
                    ).append(
                        {
                            "detected": bool(detected_offsets),
                            "detected_samples": len(detected_offsets),
                            "delay_samples": (
                                detected_offsets[0] if detected_offsets else None
                            ),
                            "requested_cpu_increase_points": magnitude,
                            "actual_cpu_increase_points": round(
                                incident_cpu - baseline_median, 3
                            ),
                        }
                    )
        per_seed[str(seed)] = seed_results

    sessions_report: dict[str, Any] = {}
    for (context, magnitude, duration), aggregate in aggregates.items():
        sessions_report.setdefault(context, {}).setdefault(
            f"+{magnitude:g}", {}
        )[f"{duration}_samples"] = {
            **dict(aggregate),
            "incident_detection_rate": (
                aggregate["detected_incidents"] / aggregate["incidents"]
            ),
            "sample_detection_rate": (
                aggregate["detected_samples"] / aggregate["incident_samples"]
            ),
            "mean_detection_delay_samples": (
                statistics.mean(delays[(context, magnitude, duration)])
                if delays[(context, magnitude, duration)]
                else None
            ),
            "mean_detection_delay_seconds": (
                statistics.mean(delays[(context, magnitude, duration)])
                if delays[(context, magnitude, duration)]
                else None
            ),
        }
    return {"by_session": sessions_report, "per_seed": per_seed}


def _chronological_transitions(seed: int) -> dict[str, Any]:
    detector = _new_detector(CANONICAL_SESSIONS)
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    detail: dict[str, dict[str, Any]] = {}

    for boundary_name, boundary_local in CHRONOLOGICAL_BOUNDARIES:
        boundary_utc = boundary_local.astimezone(timezone.utc)
        expected_phase = {
            "opening": "opening",
            "midday": "midday",
            "closing": "closing",
            "market_close": "weekday_off_session",
            "weekend_start": "weekend",
            "weekday_start": "weekday_off_session",
        }[boundary_name]
        expected_profile = (
            "weekday_market_session"
            if boundary_name in {"opening", "midday", "closing"}
            else "weekend"
            if boundary_name == "weekend_start"
            else "weekday_off_session"
        )
        event = Counter()
        for offset in range(-30, 61):
            timestamp = boundary_utc + timedelta(seconds=offset)
            sample = generate_sample(
                timestamp,
                CANONICAL_SESSIONS,
                rng=random.Random(seed + len(detail) * 1000 + offset + 30),
            )
            result = detector.evaluate(sample)
            category = (
                "boundary_sample"
                if offset == 0
                else "preceding_30_seconds"
                if offset < 0
                else "subsequent_60_seconds"
            )
            event[f"{category}_samples"] += 1
            event[f"{category}_false_positives"] += int(result.is_anomaly)
            counts[category]["samples"] += 1
            counts[category]["false_positives"] += int(result.is_anomaly)
            if offset == 0:
                if sample.workload_context["session_phase"] != expected_phase:
                    raise ValueError(
                        f"Unexpected session phase at {boundary_name} boundary."
                    )
                if (
                    sample.workload_context["workload_profile"]
                    != expected_profile
                ):
                    raise ValueError(
                        f"Unexpected workload at {boundary_name} boundary."
                    )
                event["boundary_session_phase"] = expected_phase
                event["boundary_workload_profile"] = expected_profile
            if not result.is_anomaly:
                detector.update_baseline(sample, result)
        detail[boundary_name] = dict(event)

    return {
        "window_definition": (
            "For each exact transition, 30 one-second samples precede it, the "
            "sample at the boundary is counted separately, and the next 60 "
            "one-second samples are subsequent normal samples. Windows are "
            "processed in timestamp order; gaps between transition windows are "
            "not counted."
        ),
        "chronological_order": [name for name, _ in CHRONOLOGICAL_BOUNDARIES],
        "by_category": {
            category: dict(values) for category, values in counts.items()
        },
        "by_boundary": detail,
    }


def _load_sample(row: dict[str, str]) -> TelemetrySample:
    context = json.loads(row["workload_context_json"])
    return TelemetrySample(
        timestamp=datetime.fromisoformat(row["timestamp_utc"]),
        source_label=row["source_label"],
        cpu_utilization_pct=float(row["cpu_utilization_pct"]),
        ram_utilization_pct=float(row["ram_utilization_pct"]),
        transaction_throughput_tps=int(row["transaction_throughput_tps"]),
        workload_context=context,
    )


def _reference_csv_replay(
    dataset_path: Path, cutoff: datetime
) -> dict[str, Any]:
    sessions = CANONICAL_SESSIONS
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    boundary_counts: dict[str, Counter[str]] = defaultdict(Counter)
    detector: CpuAnomalyDetector | None = None
    first_timestamp: datetime | None = None
    last_timestamp: datetime | None = None
    previous_phase: str | None = None
    previous_profile: str | None = None
    future_rows_excluded = 0
    injected_rows = 0
    source_labels: set[str] = set()
    active_transition_session: str | None = None
    following_sample_pending = False

    with dataset_path.open("r", encoding="utf-8", newline="") as dataset_file:
        reader = csv.DictReader(dataset_file)
        for row in reader:
            sample = _load_sample(row)
            if sample.timestamp > cutoff.astimezone(timezone.utc):
                future_rows_excluded += 1
                continue
            if detector is None:
                first_timestamp = sample.timestamp
                detector = CpuAnomalyDetector(
                    build_reference_baselines(
                        sessions, end_time=first_timestamp
                    )
                )
            last_timestamp = sample.timestamp
            phase = str(sample.workload_context["session_phase"])
            profile = str(sample.workload_context["workload_profile"])
            source_labels.add(sample.source_label)
            session = (
                phase
                if phase in {"opening", "midday", "closing"}
                else profile
            )
            injected = sample.workload_context.get("anomaly_injected") is True
            injected_rows += int(injected)
            result = detector.evaluate(sample)
            counts[session]["samples"] += 1
            counts[session]["false_positives"] += int(result.is_anomaly)
            counts["all"]["samples"] += 1
            counts["all"]["false_positives"] += int(result.is_anomaly)
            if previous_phase is not None and (
                phase != previous_phase or profile != previous_profile
            ):
                boundary_counts[session]["boundary_samples"] += 1
                boundary_counts[session]["boundary_false_positives"] += int(
                    result.is_anomaly
                )
                active_transition_session = session
                following_sample_pending = True
            elif following_sample_pending and active_transition_session is not None:
                boundary_counts[active_transition_session]["subsequent_samples"] += 1
                boundary_counts[active_transition_session][
                    "subsequent_false_positives"
                ] += int(result.is_anomaly)
                following_sample_pending = False
            if not result.is_anomaly and not injected:
                detector.update_baseline(sample, result)
            previous_phase = phase
            previous_profile = profile

    if detector is None or first_timestamp is None or last_timestamp is None:
        raise ValueError("No reference CSV records fall at or before the replay cutoff.")

    return {
        "source": str(dataset_path.resolve()),
        "source_sha256": hashlib.sha256(dataset_path.read_bytes()).hexdigest(),
        "source_labels": sorted(source_labels),
        "mode": "actual chronological replay of timestamped CSV rows",
        "cutoff_inclusive_utc": cutoff.astimezone(timezone.utc).isoformat(),
        "first_timestamp_utc": first_timestamp.isoformat(),
        "last_timestamp_utc": last_timestamp.isoformat(),
        "sample_interval_seconds": 60,
        "future_rows_excluded": future_rows_excluded,
        "injected_marker_rows": injected_rows,
        "by_session": {
            session: {
                **dict(values),
                "false_positive_rate": (
                    values["false_positives"] / values["samples"]
                    if values["samples"]
                    else None
                ),
            }
            for session, values in counts.items()
        },
        "transition_samples": {
            session: dict(values)
            for session, values in boundary_counts.items()
        },
        "baseline": (
            "Deterministic synthetic reference history ending at the first "
            "CSV timestamp; CSV rows themselves are replayed in order and "
            "eligible clean rows update the adaptive baseline."
        ),
    }


def _acceptance_status(legacy: dict[str, Any]) -> dict[str, Any]:
    normal = legacy["normal"]
    transition_false_positives = sum(
        seed_result["transitions"]["false_positives"]
        for seed_result in legacy["per_seed"]
    )
    modest = [
        incident
        for seed_result in legacy["per_seed"]
        for incident in seed_result["incidents"]
        if incident["requested_cpu_deviation_pct"] == 5
    ]
    moderate_sustained = [
        incident
        for seed_result in legacy["per_seed"]
        for incident in seed_result["incidents"]
        if incident["requested_cpu_deviation_pct"] == 15
        and incident["duration_samples"] == 20
    ]
    severe_sustained = [
        incident
        for seed_result in legacy["per_seed"]
        for incident in seed_result["incidents"]
        if incident["requested_cpu_deviation_pct"] == 30
        and incident["duration_samples"] == 20
    ]
    transition_results = [
        seed_result["transitions"] for seed_result in legacy["per_seed"]
    ]
    checks = {
        "normal_false_positive_rate_at_most_5_percent": (
            normal["false_positive_rate"] <= 0.05
        ),
        "zero_transition_false_positives": transition_false_positives == 0,
        "maximum_transition_false_alert_streak_below_3": max(
            result["maximum_consecutive_false_alerts"]
            for result in transition_results
        )
        < 3,
        "plus_5_not_detected": all(
            incident["detected_anomalous_samples"] == 0 for incident in modest
        ),
        "plus_15_sustained_incidents_detected": all(
            incident["detected_incidents"] == incident["injected_incidents"]
            and incident["mean_detection_delay_seconds"] < 5.5
            for incident in moderate_sustained
        ),
        "plus_30_sustained_incidents_and_samples_detected": all(
            incident["detected_incidents"] == incident["injected_incidents"]
            and incident["sample_detection_rate"] == 1
            for incident in severe_sustained
        ),
    }
    return {
        "status": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "normal_false_positives": normal["false_positives"],
        "normal_samples": normal["samples"],
        "transition_false_positives": transition_false_positives,
        "transition_samples": sum(
            seed_result["transitions"]["normal_samples"]
            for seed_result in legacy["per_seed"]
        ),
        "maximum_consecutive_transition_false_alerts": max(
            result["maximum_consecutive_false_alerts"]
            for result in transition_results
        ),
    }


def build_report(dataset_path: Path = DEFAULT_DATASET_PATH) -> dict[str, Any]:
    legacy = run_multi_seed_evaluation(LEGACY_SEEDS)
    canonical_normal = {
        "development": _normal_scenarios(DEVELOPMENT_SEEDS, CANONICAL_SESSIONS),
        "holdout": _normal_scenarios(HOLDOUT_SEEDS, CANONICAL_SESSIONS),
    }
    canonical_incidents = {
        "development": _incident_scenarios(
            DEVELOPMENT_SEEDS, CANONICAL_SESSIONS
        ),
        "holdout": _incident_scenarios(HOLDOUT_SEEDS, CANONICAL_SESSIONS),
    }
    transitions = {
        str(seed): _chronological_transitions(seed)
        for seed in HOLDOUT_SEEDS
    }
    replay = _reference_csv_replay(dataset_path, REPLAY_CUTOFF)
    return {
        "report_version": REPORT_VERSION,
        "synthetic_only": True,
        "methodology": {
            "detector_modified": False,
            "detector_thresholds_modified": False,
            "phase_conditioned_detector": False,
            "legacy_schedule": "09:15-11:30,12:30-15:30",
            "canonical_schedule": "09:15-15:30",
            "timezone": "Asia/Kolkata",
            "sample_interval_seconds": 1,
            "baseline_reference_end_utc": REFERENCE_END.isoformat(),
            "seed_protocol": {
                "legacy_acceptance": list(LEGACY_SEEDS),
                "canonical_development_only": list(DEVELOPMENT_SEEDS),
                "canonical_reserved_holdout": list(HOLDOUT_SEEDS),
                "holdout_used_for_tuning": False,
            },
            "scenario_vs_replay": (
                "Generator-based scenarios and reference_v2 CSV replay are "
                "separate results. Scenario normal/incident scores use generated "
                "samples. The replay section reads actual CSV rows up to its "
                "fixed inclusive cutoff and excludes later rows."
            ),
        },
        "legacy_phase_2_4": {
            "acceptance": _acceptance_status(legacy),
            "normal": legacy["normal"],
            "incidents": legacy["per_seed"][0]["incidents"],
            "aggregate_incidents_across_seeds": _aggregate_legacy_incidents(
                legacy["per_seed"]
            ),
            "transitions_by_seed": [
                {
                    "seed": result["seed"],
                    **result["transitions"],
                }
                for result in legacy["per_seed"]
            ],
        },
        "canonical_generator_scenarios": {
            "normal_false_positives": canonical_normal,
            "incidents": canonical_incidents,
            "chronological_transitions_by_holdout_seed": transitions,
        },
        "reference_v2_csv_replay": replay,
    }


def _aggregate_legacy_incidents(per_seed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[float, int], Counter[str]] = defaultdict(Counter)
    delays: dict[tuple[float, int], list[float]] = defaultdict(list)
    for seed_result in per_seed:
        for incident in seed_result["incidents"]:
            key = (
                incident["requested_cpu_deviation_pct"],
                incident["duration_samples"],
            )
            total = grouped[key]
            for field in (
                "injected_incidents",
                "detected_incidents",
                "incident_sample_count",
                "detected_anomalous_samples",
            ):
                total[field] += incident[field]
            if incident["mean_detection_delay_samples"] is not None:
                delays[key].extend(
                    incident["per_context"][context]["detection_delay_samples"]
                    for context in incident["per_context"]
                    if incident["per_context"][context]["detection_delay_samples"]
                    is not None
                )
    return [
        {
            "requested_cpu_deviation_pct": magnitude,
            "duration_samples": duration,
            **dict(total),
            "incident_detection_rate": (
                total["detected_incidents"] / total["injected_incidents"]
            ),
            "sample_detection_rate": (
                total["detected_anomalous_samples"]
                / total["incident_sample_count"]
            ),
            "mean_detection_delay_samples": (
                statistics.mean(delays[(magnitude, duration)])
                if delays[(magnitude, duration)]
                else None
            ),
        }
        for (magnitude, duration), total in sorted(grouped.items())
    ]


def validate_report(report: dict[str, Any]) -> None:
    if report.get("report_version") != REPORT_VERSION:
        raise ValueError("Unexpected report version.")
    if report["methodology"]["seed_protocol"]["holdout_used_for_tuning"]:
        raise ValueError("Reserved holdout results cannot be used for tuning.")
    if report["legacy_phase_2_4"]["acceptance"]["status"] not in {
        "PASS",
        "FAIL",
    }:
        raise ValueError("Legacy acceptance status is missing or invalid.")
    if report["reference_v2_csv_replay"]["injected_marker_rows"] != 0:
        raise ValueError("The reference CSV replay contains injected markers.")
    if report["reference_v2_csv_replay"]["source_labels"] != ["NSE_SIM"]:
        raise ValueError("The reference CSV replay must contain only NSE_SIM rows.")
    for cohort in ("development", "holdout"):
        normal = report["canonical_generator_scenarios"][
            "normal_false_positives"
        ][cohort]
        if set(normal) != {
            "opening",
            "midday",
            "closing",
            "weekday_off_session",
            "weekend",
        }:
            raise ValueError(f"Missing canonical normal session metrics: {cohort}.")
        for session, metrics in normal.items():
            if metrics["samples"] <= 0 or metrics["false_positives"] > metrics["samples"]:
                raise ValueError(f"Invalid normal sample totals for {session}.")
    for boundary_report in report["canonical_generator_scenarios"][
        "chronological_transitions_by_holdout_seed"
    ].values():
        categories = boundary_report["by_category"]
        if categories["boundary_sample"]["samples"] != len(
            CHRONOLOGICAL_BOUNDARIES
        ):
            raise ValueError("Boundary samples were not counted individually.")
        if categories["subsequent_60_seconds"]["samples"] != (
            60 * len(CHRONOLOGICAL_BOUNDARIES)
        ):
            raise ValueError("Subsequent normal samples have an invalid denominator.")


def write_report(report: dict[str, Any], output_path: Path) -> None:
    validate_report(report)
    with output_path.open("x", encoding="utf-8", newline="\n") as report_file:
        json.dump(report, report_file, indent=2, sort_keys=True)
        report_file.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT_PATH)
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"Refusing to overwrite existing report: {args.output}")
    report = build_report(args.dataset)
    write_report(report, args.output)
    print(
        json.dumps(
            {
                "report": str(args.output),
                "legacy_acceptance": report["legacy_phase_2_4"]["acceptance"],
                "reference_v2_replay_samples": report["reference_v2_csv_replay"][
                    "by_session"
                ]["all"]["samples"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
