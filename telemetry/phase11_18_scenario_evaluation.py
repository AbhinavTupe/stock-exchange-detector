"""Isolated, time-ordered evaluation of Phase 11.18 rolling settings."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
from pathlib import Path
import random
import statistics
from typing import Any

from telemetry.experimental_shadow import METRICS
from telemetry.phase11_18_adaptive_evaluation import (
    SESSION_SLOTS,
    SyntheticBucket,
    _base_bucket,
    _daily_load,
    _select_references,
    _weekdays,
)
from telemetry.phase11_18_detector import (
    PHASE11_18_CONFIG,
    _median_and_scale,
    score_rolling_minutes,
)
from telemetry.phase11_18_live import INDIA, _session_for, _slot_start

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROTOCOL = ROOT / "reports" / "phase11_18_scenario_protocol_20261201.json"
SLOT_SECONDS = PHASE11_18_CONFIG.bucket_seconds
FALSE_ALARM_GRACE_SECONDS = 120


@dataclass(frozen=True)
class Setting:
    threshold: float
    window_seconds: int
    persistence_seconds: int

    def key(self) -> tuple[float, int, int]:
        return (self.threshold, self.window_seconds, self.persistence_seconds)


@dataclass(frozen=True)
class ScenarioCase:
    scenario_type: str
    level: str | None
    strength_multiplier: float
    directions: dict[str, str]
    start_offset_seconds: int | None
    duration_seconds: int | None
    required_session: str | None = None
    normal_metric: str | None = None


@dataclass(frozen=True)
class LabelledEvent:
    event_id: str
    metric: str
    scenario_type: str
    level: str
    direction: str
    start_offset_seconds: int
    end_offset_seconds: int


@dataclass
class ScenarioTarget:
    case_id: str
    bucket: SyntheticBucket
    scenario_type: str
    level: str | None
    events: list[LabelledEvent]
    references: dict[str, list[list[float]]]
    reference_dates: list[date]


@dataclass(frozen=True)
class WindowFeature:
    start_offset_seconds: int
    evaluation_offset_seconds: int
    score: float
    direction: str
    longest_abnormal_run_seconds: int


def _read_protocol(path: Path) -> tuple[dict[str, Any], str]:
    content = path.read_bytes()
    protocol = json.loads(content)
    if not isinstance(protocol, dict) or protocol.get("protocol_id") != (
        "phase11_18_scenario_grid_20261201"
    ):
        raise ValueError("Unexpected or invalid Phase 11.18 scenario protocol.")
    _validate_protocol_against_live_config(protocol)
    return protocol, hashlib.sha256(content).hexdigest()


def _validate_protocol_against_live_config(protocol: dict[str, Any]) -> None:
    mirror = protocol["live_mirroring"]
    current = protocol["grid"]["current"]
    config = PHASE11_18_CONFIG
    if (
        mirror["slot_seconds"] != config.bucket_seconds
        or mirror["stride_seconds"] != config.cadence_seconds
        or mirror["per_sample_threshold"] != config.per_sample_threshold
        or mirror["references"] != config.reference_count
        or mirror["scale_floors"] != config.scale_floors
        or mirror["adaptive_weekday_matching"] is not False
        or mirror["adaptive_workload_adjustment"] is not False
        or config.weekday_matching_enabled
        or config.workload_adjustment_enabled
        or current
        != {
            "threshold": config.live_score_threshold,
            "window_seconds": config.window_seconds,
            "persistence_seconds": config.persistence_seconds,
        }
    ):
        raise ValueError("Protocol live settings no longer match the existing detector.")
    if mirror["stride_seconds"] <= 0 or mirror["slot_seconds"] % mirror["stride_seconds"]:
        raise ValueError("Protocol stride must divide the slot duration.")
    if protocol["scenario_design"]["metrics"] != list(METRICS):
        raise ValueError("Protocol metrics must match the Phase 11.18 detector metrics.")


def _scenario_catalog(protocol: dict[str, Any]) -> list[ScenarioCase]:
    design = protocol["scenario_design"]
    catalog: list[ScenarioCase] = []
    levels = design["levels"]
    for level, multiplier_text in levels.items():
        multiplier = float(multiplier_text.split()[0])
        if not math.isfinite(multiplier) or multiplier <= 0:
            raise ValueError(f"Invalid scenario strength for {level}.")
        for item in design["per_metric_event_cases_per_level"]:
            for metric in design["metrics"]:
                catalog.append(
                    ScenarioCase(
                        scenario_type=item["type"],
                        level=level,
                        strength_multiplier=multiplier,
                        directions={metric: item["direction"]},
                        start_offset_seconds=item["start_offset_seconds"],
                        duration_seconds=item["duration_seconds"],
                    )
                )
        for item in design["multi_metric_cases_per_level"]:
            catalog.append(
                ScenarioCase(
                    scenario_type="multi_metric",
                    level=level,
                    strength_multiplier=multiplier,
                    directions=dict(item["metrics_and_directions"]),
                    start_offset_seconds=item["start_offset_seconds"],
                    duration_seconds=item["duration_seconds"],
                )
            )
    for item in design["unlabelled_normal_cases_per_split"]:
        for index in range(item["count"]):
            metrics = item.get("metrics", [])
            catalog.append(
                ScenarioCase(
                    scenario_type=item["type"],
                    level=None,
                    strength_multiplier=0.0,
                    directions={},
                    start_offset_seconds=item.get("start_offset_seconds"),
                    duration_seconds=item.get("duration_seconds"),
                    required_session=item.get("required_session"),
                    normal_metric=metrics[index % len(metrics)] if metrics else None,
                )
            )
    for case in catalog:
        if any(metric not in METRICS for metric in case.directions):
            raise ValueError(f"Unknown metric in scenario {case.scenario_type}.")
        if case.normal_metric is not None and case.normal_metric not in METRICS:
            raise ValueError(f"Unknown normal-case metric in {case.scenario_type}.")
        if case.start_offset_seconds is not None and case.duration_seconds is not None:
            if (
                case.start_offset_seconds < 0
                or case.duration_seconds <= 0
                or case.start_offset_seconds + case.duration_seconds > SLOT_SECONDS
            ):
                raise ValueError(f"Scenario interval is outside its slot: {case}.")
    expected = design["expected_counts_per_split"]
    event_cases = sum(bool(case.directions) for case in catalog)
    event_count = sum(len(case.directions) for case in catalog)
    if (
        len(catalog) != expected["scenario_buckets"]
        or event_cases != expected["event_buckets"]
        or event_count != expected["labelled_metric_events"]
        or len(catalog) - event_cases != expected["normal_buckets"]
    ):
        raise ValueError("Scenario catalog does not match the pre-registered counts.")
    return catalog


def _generate_reference_history(
    seed: int,
    history_start: date,
    weekdays: int,
) -> list[SyntheticBucket]:
    rng = random.Random(seed)
    history: list[SyntheticBucket] = []
    for day_index, trading_date in enumerate(_weekdays(history_start, weekdays)):
        for slot_index, (phase, slot) in enumerate(SESSION_SLOTS):
            history.append(
                SyntheticBucket(
                    trading_date=trading_date,
                    session_phase=phase,
                    slot_start_local=slot,
                    load_factor=_daily_load(
                        day_index * len(SESSION_SLOTS) + slot_index,
                        trading_date.weekday(),
                    ),
                    values=_base_bucket(
                        trading_date, day_index, slot_index, phase, rng
                    ),
                    labels={metric: [False] * SLOT_SECONDS for metric in METRICS},
                    intervals={},
                    scenario="clean_history",
                )
            )
    return history


def _target_slots(start: date, weekdays: int) -> list[tuple[date, int, str, str]]:
    return [
        (trading_date, slot_index, phase, slot)
        for trading_date in _weekdays(start, weekdays)
        for slot_index, (phase, slot) in enumerate(SESSION_SLOTS)
    ]


def _assign_cases(
    cases: list[ScenarioCase],
    slots: list[tuple[date, int, str, str]],
    seed: int,
) -> list[tuple[ScenarioCase, tuple[date, int, str, str]]]:
    if len(cases) != len(slots):
        raise ValueError("Scenario cases must exactly fill the target split.")
    rng = random.Random(seed)
    available_slots = list(slots)
    required = [case for case in cases if case.required_session is not None]
    rng.shuffle(required)
    assignments: dict[tuple[date, int, str, str], ScenarioCase] = {}
    for case in required:
        choices = [
            slot for slot in available_slots if slot[2] == case.required_session
        ]
        if not choices:
            raise ValueError(
                f"No {case.required_session} slot available for {case.scenario_type}."
            )
        slot = choices[rng.randrange(len(choices))]
        available_slots.remove(slot)
        assignments[slot] = case
    remaining = [case for case in cases if case.required_session is None]
    rng.shuffle(remaining)
    rng.shuffle(available_slots)
    assignments.update(zip(available_slots, remaining, strict=True))
    return [(assignments[slot], slot) for slot in slots]


def _sample_scales(
    references: list[list[float]], metric: str
) -> tuple[list[float], list[float]]:
    if len(references) != PHASE11_18_CONFIG.reference_count:
        raise ValueError(f"Expected seven complete references for {metric}.")
    centers: list[float] = []
    scales: list[float] = []
    for offset in range(SLOT_SECONDS):
        center, scale = _median_and_scale(
            [reference[offset] for reference in references],
            scale_floor=PHASE11_18_CONFIG.scale_floors[metric],
        )
        centers.append(center)
        scales.append(scale)
    return centers, scales


def _apply_case(
    values: dict[str, list[float | None]],
    references: dict[str, list[list[float]]],
    case: ScenarioCase,
    labels: dict[str, list[bool]],
    intervals: dict[str, tuple[int, int]],
) -> list[tuple[str, str, int, int]]:
    event_intervals: list[tuple[str, str, int, int]] = []
    strength = case.strength_multiplier
    if case.directions:
        assert case.start_offset_seconds is not None
        assert case.duration_seconds is not None
        start = case.start_offset_seconds
        end = start + case.duration_seconds
        for metric, direction in case.directions.items():
            _, scales = _sample_scales(references[metric], metric)
            sign = 1.0 if direction == "high" else -1.0
            for offset in range(start, end):
                ramp = (
                    (offset - start + 1) / case.duration_seconds
                    if case.scenario_type.startswith("gradual_drift")
                    else 1.0
                )
                original = values[metric][offset]
                if original is None:
                    raise ValueError("Synthetic target data must be complete.")
                changed = original + sign * strength * scales[offset] * ramp
                if metric in ("cpu", "ram"):
                    changed = min(100.0, max(0.0, changed))
                else:
                    changed = max(0.0, changed)
                values[metric][offset] = changed
                labels[metric][offset] = True
            intervals[metric] = (start, end)
            event_intervals.append((metric, direction, start, end))
        return event_intervals

    if case.scenario_type == "brief_harmless_spike":
        assert case.normal_metric is not None
        assert case.start_offset_seconds is not None
        assert case.duration_seconds is not None
        metric = case.normal_metric
        _, scales = _sample_scales(references[metric], metric)
        start = case.start_offset_seconds
        end = start + case.duration_seconds
        for offset in range(start, end):
            original = values[metric][offset]
            if original is None:
                raise ValueError("Synthetic target data must be complete.")
            values[metric][offset] = original + 1.5 * scales[offset]
    elif case.scenario_type in (
        "expected_session_open_load_change",
        "expected_session_close_load_change",
    ):
        assert case.start_offset_seconds is not None
        assert case.duration_seconds is not None
        sign = 1.0 if case.scenario_type == "expected_session_open_load_change" else -1.0
        for metric in METRICS:
            _, scales = _sample_scales(references[metric], metric)
            start = case.start_offset_seconds
            end = start + case.duration_seconds
            for offset in range(start, end):
                ramp = 1.0 - (offset - start) / case.duration_seconds
                original = values[metric][offset]
                if original is None:
                    raise ValueError("Synthetic target data must be complete.")
                changed = original + sign * 0.75 * scales[offset] * ramp
                values[metric][offset] = (
                    min(100.0, max(0.0, changed))
                    if metric in ("cpu", "ram")
                    else max(0.0, changed)
                )
    return event_intervals


def generate_scenario_targets(
    protocol: dict[str, Any],
    split_name: str,
) -> tuple[list[ScenarioTarget], dict[str, Any]]:
    if split_name not in ("validation", "test"):
        raise ValueError("split_name must be validation or test.")
    reference_spec = protocol["splits"]["reference_history"]
    split = protocol["splits"][split_name]
    reference_start = date.fromisoformat(reference_spec["start"])
    target_start = date.fromisoformat(split["start"])
    reference_history = _generate_reference_history(
        protocol["seeds"]["references"],
        reference_start,
        reference_spec["weekdays"],
    )
    cases = _scenario_catalog(protocol)
    slots = _target_slots(target_start, split["weekdays"])
    if len(slots) != split["target_buckets"]:
        raise ValueError(f"{split_name} target slot count does not match protocol.")
    assignment_seed = protocol["seeds"][split_name]
    assigned_cases = _assign_cases(cases, slots, assignment_seed)
    all_dates = _weekdays(
        reference_start,
        reference_spec["weekdays"] + split["weekdays"] + 30,
    )
    day_indices = {trading_date: index for index, trading_date in enumerate(all_dates)}
    data_rng = random.Random(assignment_seed ^ 0x5EED5EED)
    targets: list[ScenarioTarget] = []
    references_by_target: dict[str, list[str]] = {}
    gap_days: list[int] = []
    for case_index, (case, slot) in enumerate(assigned_cases):
        trading_date, slot_index, phase, slot_start_local = slot
        reference_target = SyntheticBucket(
            trading_date=trading_date,
            session_phase=phase,
            slot_start_local=slot_start_local,
            load_factor=1.0,
            values={},
            labels={},
            intervals={},
            scenario="scenario_target",
        )
        selected = _select_references(
            reference_history,
            reference_target,
            weekday_matching=False,
        )
        if not selected["ready"]:
            raise ValueError(f"Insufficient past-only references for {trading_date}.")
        reference_dates = [date.fromisoformat(value) for value in selected["reference_dates"]]
        if any(reference_date >= trading_date for reference_date in reference_dates):
            raise ValueError("Reference selection included a target or future date.")
        references: dict[str, list[list[float]]] = {}
        for metric in METRICS:
            rows = selected["references"][metric]
            if any(len(row) != SLOT_SECONDS or any(value is None for value in row) for row in rows):
                raise ValueError(f"Reference data is incomplete for {metric}.")
            references[metric] = [[float(value) for value in row] for row in rows]
        values = _base_bucket(
            trading_date,
            day_indices[trading_date],
            slot_index,
            phase,
            data_rng,
        )
        labels = {metric: [False] * SLOT_SECONDS for metric in METRICS}
        intervals: dict[str, tuple[int, int]] = {}
        events_raw = _apply_case(values, references, case, labels, intervals)
        case_id = (
            f"{split_name}-{trading_date.isoformat()}-{slot_start_local}-"
            f"{case_index:02d}-{case.scenario_type}"
        )
        events = [
            LabelledEvent(
                event_id=f"{case_id}-{metric}",
                metric=metric,
                scenario_type=case.scenario_type,
                level=case.level or "",
                direction=direction,
                start_offset_seconds=start,
                end_offset_seconds=end,
            )
            for metric, direction, start, end in events_raw
        ]
        target_bucket = SyntheticBucket(
            trading_date=trading_date,
            session_phase=phase,
            slot_start_local=slot_start_local,
            load_factor=_daily_load(
                day_indices[trading_date] * len(SESSION_SLOTS) + slot_index,
                trading_date.weekday(),
            ),
            values=values,
            labels=labels,
            intervals=intervals,
            scenario=f"{case.scenario_type}:{case.level or 'normal'}",
            clean=not bool(events),
        )
        targets.append(
            ScenarioTarget(
                case_id=case_id,
                bucket=target_bucket,
                scenario_type=case.scenario_type,
                level=case.level,
                events=events,
                references=references,
                reference_dates=reference_dates,
            )
        )
        references_by_target[case_id] = [item.isoformat() for item in reference_dates]
        gap_days.append((trading_date - reference_dates[0]).days)
    expected_last = date.fromisoformat(split["expected_last_date"])
    if not targets or targets[-1].bucket.trading_date != expected_last:
        raise ValueError(f"{split_name} date span does not match protocol.")
    metadata = {
        "split": split_name,
        "scenario_buckets": len(targets),
        "event_buckets": sum(bool(target.events) for target in targets),
        "labelled_metric_events": sum(len(target.events) for target in targets),
        "normal_buckets": sum(not target.events for target in targets),
        "reference_history_start": reference_history[0].trading_date.isoformat(),
        "reference_history_end": reference_history[-1].trading_date.isoformat(),
        "target_start": targets[0].bucket.trading_date.isoformat(),
        "target_end": targets[-1].bucket.trading_date.isoformat(),
        "latest_reference_gap_calendar_days": {
            "minimum": min(gap_days),
            "maximum": max(gap_days),
            "mean": statistics.fmean(gap_days),
        },
        "reference_dates_by_target": references_by_target,
    }
    expected_gap = protocol["splits"]["expected_latest_reference_gap_calendar_days"][split_name]
    if (
        metadata["latest_reference_gap_calendar_days"]["minimum"] != expected_gap["minimum"]
        or metadata["latest_reference_gap_calendar_days"]["maximum"] != expected_gap["maximum"]
    ):
        raise ValueError(f"{split_name} reference-to-target gap differs from protocol.")
    return targets, metadata


def _eligible_windows(
    bucket: SyntheticBucket,
    window_seconds: int,
    stride_seconds: int,
) -> list[tuple[int, int]]:
    slot_start = datetime.combine(
        bucket.trading_date,
        time.fromisoformat(bucket.slot_start_local),
        tzinfo=INDIA,
    )
    result: list[tuple[int, int]] = []
    for evaluation_offset in range(window_seconds, SLOT_SECONDS, stride_seconds):
        start_offset = evaluation_offset - window_seconds + 1
        end_offset = evaluation_offset + 1
        sample_times = [
            slot_start + timedelta(seconds=offset)
            for offset in range(start_offset, end_offset)
        ]
        if all(
            _session_for(local) == bucket.session_phase
            and _slot_start(local) == slot_start
            for local in sample_times
        ):
            result.append((start_offset, end_offset))
    return result


def _compute_window_feature(
    target: list[float],
    references: list[list[float]],
    centers: list[float],
    scales: list[float],
    start_offset: int,
    end_offset: int,
    metric: str,
) -> WindowFeature:
    scale_floor = PHASE11_18_CONFIG.scale_floors[metric]
    target_window = target[start_offset:end_offset]
    reference_means = [
        statistics.fmean(reference[start_offset:end_offset])
        for reference in references
    ]
    expected, robust_scale = _median_and_scale(
        reference_means,
        scale_floor=scale_floor,
    )
    signed_score = (statistics.fmean(target_window) - expected) / robust_scale
    sign = 1.0 if signed_score >= 0 else -1.0
    run = longest_run = 0
    for offset in range(start_offset, end_offset):
        if sign * (target[offset] - centers[offset]) / scales[offset] >= (
            PHASE11_18_CONFIG.per_sample_threshold
        ):
            run += 1
            longest_run = max(longest_run, run)
        else:
            run = 0
    return WindowFeature(
        start_offset_seconds=start_offset,
        evaluation_offset_seconds=end_offset - 1,
        score=abs(signed_score),
        direction="HIGH" if sign > 0 else "LOW",
        longest_abnormal_run_seconds=longest_run,
    )


def _build_features(
    targets: list[ScenarioTarget],
    protocol: dict[str, Any],
    window_sizes: list[int] | None = None,
) -> dict[tuple[str, str, int], list[WindowFeature]]:
    stride = protocol["grid"]["stride_seconds"]
    selected_window_sizes = (
        protocol["grid"]["window_seconds"]
        if window_sizes is None
        else window_sizes
    )
    features: dict[tuple[str, str, int], list[WindowFeature]] = {}
    for target in targets:
        for metric in METRICS:
            series = target.bucket.values[metric]
            if any(value is None for value in series):
                raise ValueError("Scenario target values must be complete.")
            values = [float(value) for value in series]
            references = target.references[metric]
            centers, scales = _sample_scales(references, metric)
            for window_seconds in selected_window_sizes:
                key = (target.case_id, metric, window_seconds)
                features[key] = [
                    _compute_window_feature(
                        values,
                        references,
                        centers,
                        scales,
                        start_offset,
                        end_offset,
                        metric,
                    )
                    for start_offset, end_offset in _eligible_windows(
                        target.bucket,
                        window_seconds,
                        stride,
                    )
                ]
    return features


def _alarm(feature: WindowFeature, setting: Setting) -> bool:
    return (
        feature.score >= setting.threshold
        and feature.longest_abnormal_run_seconds >= setting.persistence_seconds
    )


def _in_event_grace(offset: int, event: LabelledEvent) -> bool:
    return (
        event.start_offset_seconds
        <= offset
        <= event.end_offset_seconds + FALSE_ALARM_GRACE_SECONDS
    )


def _summarize_setting(
    targets: list[ScenarioTarget],
    features: dict[tuple[str, str, int], list[WindowFeature]],
    setting: Setting,
) -> dict[str, Any]:
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    event_rows: list[dict[str, Any]] = []
    false_alarm_details: list[dict[str, Any]] = []
    exposure_seconds = 0
    for target in targets:
        for metric in METRICS:
            key = (target.case_id, metric, setting.window_seconds)
            windows = features[key]
            events = [event for event in target.events if event.metric == metric]
            detected: dict[str, list[int]] = {event.event_id: [] for event in events}
            unmatched: list[WindowFeature] = []
            group_key = (target.scenario_type, metric)
            group = grouped.setdefault(
                group_key,
                {
                    "scenario_type": target.scenario_type,
                    "metric": metric,
                    "normal_case": not target.events,
                    "event_count": 0,
                    "tp": 0,
                    "fn": 0,
                    "fp_episodes": 0,
                    "exposure_seconds": 0,
                    "event_delays": [],
                    "false_alarm_decisions": 0,
                },
            )
            for event in events:
                group["event_count"] += 1
            for feature in windows:
                if not _alarm(feature, setting):
                    continue
                matching_event = next(
                    (
                        event for event in events
                        if _in_event_grace(
                            feature.evaluation_offset_seconds,
                            event,
                        )
                    ),
                    None,
                )
                if matching_event is not None:
                    detected[matching_event.event_id].append(
                        feature.evaluation_offset_seconds
                    )
                else:
                    unmatched.append(feature)
            for event in events:
                detection_offsets = detected[event.event_id]
                detected_event = bool(detection_offsets)
                delay = (
                    min(detection_offsets) - event.start_offset_seconds
                    if detected_event
                    else None
                )
                group["tp" if detected_event else "fn"] += 1
                if delay is not None:
                    group["event_delays"].append(delay)
                event_rows.append(
                    {
                        **asdict(event),
                        "case_id": target.case_id,
                        "detected": detected_event,
                        "detection_delay_seconds": delay,
                        "first_detection_offset_seconds": (
                            min(detection_offsets) if detection_offsets else None
                        ),
                    }
                )
            episodes: list[list[WindowFeature]] = []
            for feature in unmatched:
                if (
                    not episodes
                    or feature.evaluation_offset_seconds
                    - episodes[-1][-1].evaluation_offset_seconds
                    > FALSE_ALARM_GRACE_SECONDS
                ):
                    episodes.append([])
                episodes[-1].append(feature)
            group["fp_episodes"] += len(episodes)
            group["false_alarm_decisions"] += len(unmatched)
            for episode in episodes:
                false_alarm_details.append(
                    {
                        "case_id": target.case_id,
                        "scenario_type": target.scenario_type,
                        "metric": metric,
                        "first_evaluation_offset_seconds": (
                            episode[0].evaluation_offset_seconds
                        ),
                        "last_evaluation_offset_seconds": (
                            episode[-1].evaluation_offset_seconds
                        ),
                        "decision_count": len(episode),
                    }
                )
            for feature in windows:
                if not any(
                    _in_event_grace(feature.evaluation_offset_seconds, event)
                    for event in events
                ):
                    group["exposure_seconds"] += PHASE11_18_CONFIG.cadence_seconds
                    exposure_seconds += PHASE11_18_CONFIG.cadence_seconds

    total_tp = sum(group["tp"] for group in grouped.values())
    total_fn = sum(group["fn"] for group in grouped.values())
    total_fp = sum(group["fp_episodes"] for group in grouped.values())
    precision = total_tp / (total_tp + total_fp) if total_tp + total_fp else 0.0
    recall = total_tp / (total_tp + total_fn) if total_tp + total_fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    delays = [
        delay
        for group in grouped.values()
        for delay in group["event_delays"]
    ]
    scenario_metric_results: list[dict[str, Any]] = []
    normal_case_results: list[dict[str, Any]] = []
    for group in sorted(grouped.values(), key=lambda item: (item["scenario_type"], item["metric"])):
        group_precision = (
            group["tp"] / (group["tp"] + group["fp_episodes"])
            if group["tp"] + group["fp_episodes"] else 0.0
        )
        group_recall = (
            group["tp"] / (group["tp"] + group["fn"])
            if group["tp"] + group["fn"] else 0.0
        )
        group["precision"] = group_precision
        group["recall"] = group_recall
        group["f1"] = (
            2 * group_precision * group_recall / (group_precision + group_recall)
            if group_precision + group_recall else 0.0
        )
        group["mean_detection_delay_seconds"] = (
            statistics.fmean(group["event_delays"])
            if group["event_delays"] else None
        )
        group["false_alarms_per_hour"] = (
            group["fp_episodes"] / (group["exposure_seconds"] / 3600)
            if group["exposure_seconds"] else 0.0
        )
        group.pop("event_delays")
        if not group["normal_case"]:
            scenario_metric_results.append(group)
        else:
            normal_case_results.append(group)
    total_exposure_hours = exposure_seconds / 3600
    return {
        "setting": asdict(setting),
        "tp_events": total_tp,
        "fn_events": total_fn,
        "false_alarm_episodes": total_fp,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "mean_detection_delay_seconds": statistics.fmean(delays) if delays else None,
        "eligible_metric_hours": total_exposure_hours,
        "false_alarms_per_hour": total_fp / total_exposure_hours if total_exposure_hours else 0.0,
        "by_scenario_type_and_metric": scenario_metric_results,
        "normal_case_results": normal_case_results,
        "missed_events": [row for row in event_rows if not row["detected"]],
        "false_alarm_details": false_alarm_details,
    }


def evaluate_setting(
    targets: list[ScenarioTarget],
    features: dict[tuple[str, str, int], list[WindowFeature]],
    setting: Setting,
) -> dict[str, Any]:
    return _summarize_setting(targets, features, setting)


def _settings(protocol: dict[str, Any]) -> list[Setting]:
    grid = protocol["grid"]
    settings = [
        Setting(float(threshold), int(window), int(persistence))
        for threshold in grid["thresholds"]
        for window in grid["window_seconds"]
        for persistence in grid["persistence_seconds"]
    ]
    expected_count = grid["candidate_count"]
    if len(settings) != expected_count:
        raise ValueError("Candidate settings do not match the registered grid size.")
    current = Setting(**grid["current"])
    if current not in settings:
        raise ValueError("Current settings must be included in the candidate grid.")
    stride = grid["stride_seconds"]
    if any(
        setting.window_seconds < stride
        or setting.window_seconds > SLOT_SECONDS
        or setting.window_seconds % stride
        or setting.persistence_seconds > setting.window_seconds
        for setting in settings
    ):
        raise ValueError("Grid contains an invalid window or persistence setting.")
    return settings


def _select_setting(
    results: list[dict[str, Any]],
    protocol: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    current_setting = Setting(**protocol["grid"]["current"])
    by_key = {
        (
            result["setting"]["threshold"],
            result["setting"]["window_seconds"],
            result["setting"]["persistence_seconds"],
        ): result
        for result in results
    }
    current = by_key[current_setting.key()]
    max_f1 = max(result["f1"] for result in results if (
        result["false_alarms_per_hour"] <= current["false_alarms_per_hour"]
    ))
    tied = [
        result for result in results
        if result["false_alarms_per_hour"] <= current["false_alarms_per_hour"]
        and math.isclose(result["f1"], max_f1, rel_tol=0.0, abs_tol=1e-12)
    ]
    if any(result["setting"] == asdict(current_setting) for result in tied):
        selected = current
    else:
        selected = min(
            tied,
            key=lambda result: (
                result["false_alarm_episodes"],
                (
                    result["mean_detection_delay_seconds"]
                    if result["mean_detection_delay_seconds"] is not None
                    else math.inf
                ),
                result["setting"]["threshold"],
                result["setting"]["window_seconds"],
                result["setting"]["persistence_seconds"],
            ),
        )
    top_five = sorted(
        results,
        key=lambda result: (
            -result["f1"],
            result["setting"]["threshold"],
            result["setting"]["window_seconds"],
            result["setting"]["persistence_seconds"],
        ),
    )[:5]
    return selected, {
        "current": current,
        "eligible_f1": max_f1,
        "eligible_candidates": sum(
            result["false_alarms_per_hour"] <= current["false_alarms_per_hour"]
            for result in results
        ),
        "top_five": top_five,
    }


def _deliverable_path(protocol: dict[str, Any], name: str) -> Path:
    relative = Path(protocol["deliverables"][name])
    path = (ROOT / relative).resolve()
    if ROOT not in path.parents:
        raise ValueError(f"Deliverable path escapes repository root: {relative}.")
    return path


def _ensure_absent(paths: list[Path]) -> None:
    existing = [str(path) for path in paths if path.exists()]
    if existing:
        raise FileExistsError(
            "Refusing to overwrite existing evaluation deliverables: "
            + ", ".join(existing)
        )


def _write_json_new(path: Path, payload: dict[str, Any]) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(payload, file, indent=2, sort_keys=True, allow_nan=False)
        file.write("\n")


def run_validation(protocol_path: Path = DEFAULT_PROTOCOL) -> dict[str, Any]:
    protocol, protocol_sha256 = _read_protocol(protocol_path)
    validation_path = _deliverable_path(protocol, "validation_intermediate")
    freeze_path = _deliverable_path(protocol, "selection_freeze")
    _ensure_absent([validation_path, freeze_path])
    targets, metadata = generate_scenario_targets(protocol, "validation")
    features = _build_features(targets, protocol)
    settings = _settings(protocol)
    results = [evaluate_setting(targets, features, setting) for setting in settings]
    selected, selection_summary = _select_setting(results, protocol)
    validation_payload = {
        "protocol_id": protocol["protocol_id"],
        "protocol_sha256": protocol_sha256,
        "dataset": metadata,
        "grid_results": results,
        "selection": {
            "selected_setting": selected["setting"],
            "selected_validation_metrics": {
                key: selected[key]
                for key in (
                    "tp_events", "fn_events", "false_alarm_episodes", "precision",
                    "recall", "f1", "mean_detection_delay_seconds",
                    "eligible_metric_hours", "false_alarms_per_hour",
                )
            },
            "current_setting_metrics": {
                key: selection_summary["current"][key]
                for key in (
                    "tp_events", "fn_events", "false_alarm_episodes", "precision",
                    "recall", "f1", "mean_detection_delay_seconds",
                    "eligible_metric_hours", "false_alarms_per_hour",
                )
            },
            "eligible_candidates": selection_summary["eligible_candidates"],
            "highest_eligible_f1": selection_summary["eligible_f1"],
            "top_five": selection_summary["top_five"],
        },
    }
    freeze_payload = {
        "protocol_id": protocol["protocol_id"],
        "protocol_sha256": protocol_sha256,
        "selection_rule": protocol["selection"],
        "selected_setting": selected["setting"],
        "selected_validation_metrics": validation_payload["selection"][
            "selected_validation_metrics"
        ],
        "current_validation_metrics": validation_payload["selection"][
            "current_setting_metrics"
        ],
        "test_has_not_been_generated": True,
    }
    _write_json_new(validation_path, validation_payload)
    _write_json_new(freeze_path, freeze_payload)
    return {
        "validation_path": validation_path,
        "freeze_path": freeze_path,
        "selection": validation_payload["selection"],
    }


def _render_markdown(report: dict[str, Any]) -> str:
    selected = report["selected_setting"]
    current = report["current_setting"]
    validation = report["validation"]
    selected_metrics = report["test_results"]["selected"]["metrics"]
    current_metrics = report["test_results"]["current"]["metrics"]
    lines = [
        "# Phase 11.18 Scenario Evaluation",
        "",
        f"Protocol: `{report['protocol_id']}`. Synthetic scenarios only.",
        "",
        "## Frozen selection",
        "",
        "| Run | Threshold | Window (s) | Persistence (s) | TP | FN | FP episodes | Precision | Recall | F1 | False alarms/hour |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, setting, metrics in (
        ("Selected", selected, selected_metrics),
        ("Current", current, current_metrics),
    ):
        lines.append(
            f"| {label} | {setting['threshold']:.1f} | {setting['window_seconds']} | "
            f"{setting['persistence_seconds']} | {metrics['tp_events']} | "
            f"{metrics['fn_events']} | {metrics['false_alarm_episodes']} | "
            f"{metrics['precision']:.3f} | {metrics['recall']:.3f} | "
            f"{metrics['f1']:.3f} | {metrics['false_alarms_per_hour']:.3f} |"
        )
    lines.extend(["", "## Validation ranking", ""])
    lines.append(
        "| Setting | F1 | FP episodes | False alarms/hour | Mean delay (s) |"
    )
    lines.append("|---|---:|---:|---:|---:|")
    validation_rows = [
        *validation["selection"]["top_five"],
        {
            "setting": report["current_setting"],
            **validation["selection"]["current_setting_metrics"],
        },
    ]
    for row in validation_rows:
        setting = row["setting"]
        lines.append(
            f"| {setting['threshold']:.1f} / {setting['window_seconds']} / "
            f"{setting['persistence_seconds']} | {row['f1']:.3f} | "
            f"{row['false_alarm_episodes']} | {row['false_alarms_per_hour']:.3f} | "
            f"{row['mean_detection_delay_seconds'] if row['mean_detection_delay_seconds'] is not None else 'n/a'} |"
        )
    lines.extend(["", "## Test results by scenario and metric", ""])
    lines.append(
        "| Run | Scenario | Metric | Events | TP | FN | FP episodes | Mean delay (s) |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---:|")
    for run_name in ("selected", "current"):
        for row in report["test_results"][run_name]["by_scenario_type_and_metric"]:
            lines.append(
                f"| {run_name} | {row['scenario_type']} | {row['metric']} | "
                f"{row['event_count']} | {row['tp']} | {row['fn']} | "
                f"{row['fp_episodes']} | "
                f"{row['mean_detection_delay_seconds'] if row['mean_detection_delay_seconds'] is not None else 'n/a'} |"
            )
    lines.extend(["", "## Test normal cases", ""])
    lines.append("| Run | Normal scenario | Metric | FP episodes | False alarms/hour |")
    lines.append("|---|---|---|---:|---:|")
    for run_name in ("selected", "current"):
        for row in report["test_results"][run_name]["normal_case_results"]:
            lines.append(
                f"| {run_name} | {row['scenario_type']} | {row['metric']} | "
                f"{row['fp_episodes']} | {row['false_alarms_per_hour']:.3f} |"
            )
    lines.extend(["", "## Missed events", ""])
    for run_name in ("selected", "current"):
        missed = report["test_results"][run_name]["missed_events"]
        lines.append(f"- {run_name}: {len(missed)} missed labelled events.")
    lines.extend(["", "## Limitations", ""])
    lines.extend(f"- {limitation}" for limitation in report["limitations"])
    return "\n".join(lines) + "\n"


def run_frozen_test(protocol_path: Path = DEFAULT_PROTOCOL) -> dict[str, Any]:
    protocol, protocol_sha256 = _read_protocol(protocol_path)
    validation_path = _deliverable_path(protocol, "validation_intermediate")
    freeze_path = _deliverable_path(protocol, "selection_freeze")
    final_json_path = _deliverable_path(protocol, "final_json")
    final_markdown_path = _deliverable_path(protocol, "final_markdown")
    _ensure_absent([final_json_path, final_markdown_path])
    with validation_path.open(encoding="utf-8") as file:
        validation = json.load(file)
    with freeze_path.open(encoding="utf-8") as file:
        freeze = json.load(file)
    if (
        validation.get("protocol_sha256") != protocol_sha256
        or freeze.get("protocol_sha256") != protocol_sha256
        or freeze.get("protocol_id") != protocol["protocol_id"]
        or freeze.get("test_has_not_been_generated") is not True
    ):
        raise ValueError("Validation/freeze evidence does not match the protocol.")
    frozen_setting = Setting(**freeze["selected_setting"])
    current_setting = Setting(**protocol["grid"]["current"])
    targets, metadata = generate_scenario_targets(protocol, "test")
    test_window_sizes = sorted(
        {frozen_setting.window_seconds, current_setting.window_seconds}
    )
    features = _build_features(targets, protocol, test_window_sizes)
    selected_result = evaluate_setting(targets, features, frozen_setting)
    current_result = (
        selected_result
        if frozen_setting == current_setting
        else evaluate_setting(targets, features, current_setting)
    )

    def test_summary(result: dict[str, Any]) -> dict[str, Any]:
        return {
            "metrics": {
                key: result[key]
                for key in (
                    "tp_events", "fn_events", "false_alarm_episodes", "precision",
                    "recall", "f1", "mean_detection_delay_seconds",
                    "eligible_metric_hours", "false_alarms_per_hour",
                )
            },
            "by_scenario_type_and_metric": result["by_scenario_type_and_metric"],
            "missed_events": result["missed_events"],
            "false_alarm_details": result["false_alarm_details"],
            "normal_case_results": result["normal_case_results"],
        }

    report = {
        "protocol_id": protocol["protocol_id"],
        "protocol_sha256": protocol_sha256,
        "dataset": metadata,
        "validation": {
            "dataset": validation["dataset"],
            "selection": validation["selection"],
            "grid_results": validation["grid_results"],
        },
        "selected_setting": asdict(frozen_setting),
        "current_setting": asdict(current_setting),
        "test_results": {
            "selected": test_summary(selected_result),
            "current": test_summary(current_result),
            "same_setting_evaluated_once": frozen_setting == current_setting,
        },
        "limitations": protocol["limitations"],
    }
    _write_json_new(final_json_path, report)
    with final_markdown_path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(_render_markdown(report))
    return {
        "final_json_path": final_json_path,
        "final_markdown_path": final_markdown_path,
        "report": report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("validation", "test"))
    parser.add_argument("--protocol", type=Path, default=DEFAULT_PROTOCOL)
    args = parser.parse_args(argv)
    if args.stage == "validation":
        result = run_validation(args.protocol)
        print(f"Validation results: {result['validation_path']}")
        print(f"Selection freeze: {result['freeze_path']}")
        print(json.dumps(result["selection"], indent=2, sort_keys=True))
    else:
        result = run_frozen_test(args.protocol)
        print(f"Final JSON: {result['final_json_path']}")
        print(f"Final Markdown: {result['final_markdown_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
