"""Pre-registered offline post-processing evaluation for Phase 11.18 alarms."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import statistics
from typing import Any

from telemetry.phase11_18_detector import PHASE11_18_CONFIG, _median_and_scale
from telemetry.real_data_eval import NabSeries, load_nab_series

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL_PATH = ROOT / "reports" / "false_alarm_reduction_protocol_20261203.json"
SELECTION_PATH = ROOT / "reports" / "false_alarm_reduction_selection_20261203.json"
PROTOCOL_SHA256 = "22ad6a214b90cbf0922fbd12d0efdfd6bd2534c60f0bf9a3f534d56a1d052f3c"
SCENARIO_PROTOCOL_SHA256 = "0de6cdab3bffa3f6e7d96d50b701e77371664a5d04a6d55f15f0d7419ff9f173"
SLOT_SECONDS = PHASE11_18_CONFIG.bucket_seconds
STRIDE_SECONDS = PHASE11_18_CONFIG.cadence_seconds
REFERENCE_COUNT = PHASE11_18_CONFIG.reference_count
ALARM_EPISODE_GAP_SECONDS = 120
MINUTES_PER_ALARM_DECISION = STRIDE_SECONDS / 60


@dataclass(frozen=True)
class DecisionPoint:
    timestamp: datetime | int
    slot_index: int
    signed_score: float
    longest_abnormal_run_seconds: int
    target_window_mean: float
    reference_window_median: float


def _read_protocol(path: Path = PROTOCOL_PATH) -> tuple[dict[str, Any], str]:
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != PROTOCOL_SHA256:
        raise ValueError("Frozen false-alarm protocol hash does not match.")
    protocol = json.loads(content)
    if not isinstance(protocol, dict) or protocol.get("frozen_before_execution") is not True:
        raise ValueError("False-alarm protocol must be a frozen JSON object.")
    validate_splits(protocol)
    return protocol, digest


def validate_splits(protocol: dict[str, Any]) -> None:
    """Require the registered design and held-out lists to partition source series."""
    source = protocol["source"]["series"]
    design = protocol["splits"]["design"]
    held_out = protocol["splits"]["held_out"]
    if len(set(source)) != len(source) or len(set(design)) != len(design):
        raise ValueError("Protocol source and design series must be unique.")
    if len(set(held_out)) != len(held_out):
        raise ValueError("Protocol held-out series must be unique.")
    if set(design) & set(held_out) or set(design) | set(held_out) != set(source):
        raise ValueError("Design and held-out splits must be disjoint and cover all series.")


def candidate_decisions(
    points: list[DecisionPoint],
    candidate_id: str,
) -> list[bool]:
    """Apply one frozen candidate rule to ordered decision points."""
    if candidate_id not in {f"C{index}" for index in range(8)}:
        raise ValueError(f"Unknown candidate: {candidate_id}.")

    fired: list[bool] = []
    current_slot: int | None = None
    hysteresis_active = False
    persistence_start: datetime | int | None = None
    previous_persistence_time: datetime | int | None = None
    persistence_seconds = 60 if candidate_id == "C2" else 30

    for point in points:
        if point.slot_index != current_slot:
            current_slot = point.slot_index
            hysteresis_active = False
            persistence_start = None
            previous_persistence_time = None

        base_trigger = (
            abs(point.signed_score) >= 4.0
            and point.longest_abnormal_run_seconds >= 10
        )
        change = abs(point.target_window_mean - point.reference_window_median)
        if candidate_id in ("C0", "C1", "C2"):
            qualifies = base_trigger
        elif candidate_id == "C3":
            if hysteresis_active and abs(point.signed_score) < 2.5:
                hysteresis_active = False
            elif not hysteresis_active and base_trigger:
                hysteresis_active = True
            qualifies = hysteresis_active
        elif candidate_id == "C4":
            qualifies = base_trigger and change >= 5.0
        elif candidate_id == "C5":
            qualifies = base_trigger and change >= 10.0
        elif candidate_id == "C6":
            qualifies = base_trigger and change >= 5.0
        else:
            if hysteresis_active and abs(point.signed_score) < 2.5:
                hysteresis_active = False
            elif not hysteresis_active and base_trigger:
                hysteresis_active = True
            qualifies = hysteresis_active and change >= 5.0

        if candidate_id not in ("C1", "C2", "C6", "C7"):
            fired.append(qualifies)
            continue

        if not qualifies:
            persistence_start = None
            previous_persistence_time = None
            fired.append(False)
            continue

        if (
            persistence_start is None
            or previous_persistence_time is None
            or _seconds_between(point.timestamp, previous_persistence_time) != STRIDE_SECONDS
        ):
            persistence_start = point.timestamp
        previous_persistence_time = point.timestamp
        fired.append(
            _seconds_between(point.timestamp, persistence_start) >= persistence_seconds
        )

    return fired


def _seconds_between(
    later: datetime | int,
    earlier: datetime | int,
) -> float:
    if isinstance(later, datetime) and isinstance(earlier, datetime):
        return (later - earlier).total_seconds()
    if isinstance(later, int) and isinstance(earlier, int):
        return float(later - earlier)
    raise TypeError("Decision timestamps must use a consistent type.")


def _prefix_sums(values: list[float]) -> list[float]:
    result = [0.0]
    for value in values:
        result.append(result[-1] + value)
    return result


def _window_features(
    target: list[float],
    references: list[list[float]],
    timestamp_offset: int,
    slot_index: int,
    base_timestamp: datetime,
) -> list[DecisionPoint]:
    reference_prefixes = [_prefix_sums(reference) for reference in references]
    point_centers: list[float] = []
    point_scales: list[float] = []
    for sample_offset in range(SLOT_SECONDS):
        center, scale = _median_and_scale(
            [reference[sample_offset] for reference in references],
            scale_floor=PHASE11_18_CONFIG.scale_floors["cpu"],
        )
        point_centers.append(center)
        point_scales.append(scale)

    target_prefix = _prefix_sums(target)
    points: list[DecisionPoint] = []
    for evaluation_offset in range(60, SLOT_SECONDS, STRIDE_SECONDS):
        start = evaluation_offset - 60 + 1
        end = evaluation_offset + 1
        target_mean = (target_prefix[end] - target_prefix[start]) / 60
        reference_means = [
            (prefix[end] - prefix[start]) / 60
            for prefix in reference_prefixes
        ]
        expected, scale = _median_and_scale(
            reference_means,
            scale_floor=PHASE11_18_CONFIG.scale_floors["cpu"],
        )
        signed_score = (target_mean - expected) / scale
        sign = 1.0 if signed_score >= 0 else -1.0
        run = longest_run = 0
        for offset in range(start, end):
            if (
                sign * (target[offset] - point_centers[offset])
                / point_scales[offset]
                >= PHASE11_18_CONFIG.per_sample_threshold
            ):
                run += 1
                longest_run = max(longest_run, run)
            else:
                run = 0
        points.append(
            DecisionPoint(
                timestamp=base_timestamp
                + timedelta(seconds=timestamp_offset + evaluation_offset),
                slot_index=slot_index,
                signed_score=signed_score,
                longest_abnormal_run_seconds=longest_run,
                target_window_mean=target_mean,
                reference_window_median=expected,
            )
        )
    return points


def _series_points(series: NabSeries) -> list[DecisionPoint]:
    slot_count = len(series.values) // SLOT_SECONDS
    clean_slots: list[int] = []
    points: list[DecisionPoint] = []
    for slot_index in range(slot_count):
        slot_start = series.timestamps[slot_index * SLOT_SECONDS]
        slot_is_labeled = any(
            window.start <= slot_start + timedelta(seconds=SLOT_SECONDS - 1)
            and window.end >= slot_start
            for window in series.anomaly_windows
        )
        if slot_index < REFERENCE_COUNT:
            if not slot_is_labeled:
                clean_slots.append(slot_index)
            continue

        reference_indices = [
            index for index in reversed(clean_slots) if index < slot_index
        ][:REFERENCE_COUNT]
        if len(reference_indices) < REFERENCE_COUNT:
            if not slot_is_labeled:
                clean_slots.append(slot_index)
            continue

        target_offset = slot_index * SLOT_SECONDS
        target = list(series.values[target_offset:target_offset + SLOT_SECONDS])
        references = [
            list(
                series.values[
                    reference_index * SLOT_SECONDS:
                    (reference_index + 1) * SLOT_SECONDS
                ]
            )
            for reference_index in reference_indices
        ]
        points.extend(
            _window_features(
                target,
                references,
                target_offset,
                slot_index,
                series.timestamps[0],
            )
        )
        if not slot_is_labeled:
            clean_slots.append(slot_index)

    return points


def _summarize_series_candidate(
    series: NabSeries,
    points: list[DecisionPoint],
    candidate_id: str,
) -> dict[str, Any]:
    decisions = candidate_decisions(points, candidate_id)
    normal_decisions = 0
    false_alarm_times: list[datetime] = []
    detected_decisions: list[datetime] = []
    for point, fired in zip(points, decisions, strict=True):
        if not isinstance(point.timestamp, datetime):
            raise TypeError("Real-series decision timestamps must be datetimes.")
        is_labeled = any(
            window.start <= point.timestamp <= window.end
            for window in series.anomaly_windows
        )
        if is_labeled:
            if fired:
                detected_decisions.append(point.timestamp)
        else:
            normal_decisions += 1
            if fired:
                false_alarm_times.append(point.timestamp)

    episodes = 0
    previous: datetime | None = None
    for timestamp in false_alarm_times:
        if (
            previous is None
            or (timestamp - previous).total_seconds() > ALARM_EPISODE_GAP_SECONDS
        ):
            episodes += 1
        previous = timestamp

    window_rows: list[dict[str, Any]] = []
    delays: list[float] = []
    for window in series.anomaly_windows:
        matches = [
            timestamp
            for timestamp in detected_decisions
            if window.start <= timestamp <= window.end
        ]
        delay = (min(matches) - window.start).total_seconds() if matches else None
        if delay is not None:
            delays.append(delay)
        window_rows.append(
            {
                "start_utc": window.start.isoformat(),
                "end_utc": window.end.isoformat(),
                "detected": bool(matches),
                "first_detection_utc": min(matches).isoformat() if matches else None,
                "time_to_detect_seconds": delay,
            }
        )

    exposure_hours = normal_decisions * STRIDE_SECONDS / 3600
    false_alarm_decisions = len(false_alarm_times)
    false_alarm_minutes = false_alarm_decisions * MINUTES_PER_ALARM_DECISION
    return {
        "series_key": series.series_key,
        "normal_exposure_decisions": normal_decisions,
        "normal_exposure_hours": exposure_hours,
        "false_alarm_decisions_outside_windows": false_alarm_decisions,
        "false_alarm_minutes_outside_windows": false_alarm_minutes,
        "false_alarm_episodes_outside_windows": episodes,
        "false_alarm_episodes_per_hour": (
            episodes / exposure_hours if exposure_hours else None
        ),
        "false_alarm_minutes_per_hour": (
            false_alarm_minutes / exposure_hours if exposure_hours else None
        ),
        "labeled_windows": len(series.anomaly_windows),
        "detected_windows": len(delays),
        "time_to_detect_seconds": _delay_summary(delays),
        "labeled_window_results": window_rows,
    }


def _delay_summary(delays: list[float]) -> dict[str, float | None]:
    return {
        "mean": statistics.fmean(delays) if delays else None,
        "median": statistics.median(delays) if delays else None,
        "min": min(delays) if delays else None,
        "max": max(delays) if delays else None,
    }


def _pool_series_results(rows: list[dict[str, Any]]) -> dict[str, Any]:
    exposure = sum(row["normal_exposure_hours"] for row in rows)
    decisions = sum(row["false_alarm_decisions_outside_windows"] for row in rows)
    episodes = sum(row["false_alarm_episodes_outside_windows"] for row in rows)
    minutes = sum(row["false_alarm_minutes_outside_windows"] for row in rows)
    delays = [
        window["time_to_detect_seconds"]
        for row in rows
        for window in row["labeled_window_results"]
        if window["time_to_detect_seconds"] is not None
    ]
    return {
        "series_count": len(rows),
        "normal_exposure_hours": exposure,
        "false_alarm_decisions_outside_windows": decisions,
        "false_alarm_minutes_outside_windows": minutes,
        "false_alarm_episodes_outside_windows": episodes,
        "false_alarm_episodes_per_hour": episodes / exposure if exposure else None,
        "false_alarm_minutes_per_hour": minutes / exposure if exposure else None,
        "labeled_windows": sum(row["labeled_windows"] for row in rows),
        "detected_windows": sum(row["detected_windows"] for row in rows),
        "time_to_detect_seconds": _delay_summary(delays),
    }


def _candidate_metrics(
    series_points: list[tuple[NabSeries, list[DecisionPoint]]],
) -> dict[str, dict[str, Any]]:
    return {
        candidate_id: _one_candidate_metrics(series_points, candidate_id)
        for candidate_id in (f"C{index}" for index in range(8))
    }


def _one_candidate_metrics(
    series_points: list[tuple[NabSeries, list[DecisionPoint]]],
    candidate_id: str,
) -> dict[str, Any]:
    per_series = [
        _summarize_series_candidate(series, points, candidate_id)
        for series, points in series_points
    ]
    return {
        "pooled": _pool_series_results(per_series),
        "per_series": per_series,
    }


_COMPLEXITY = {
    "C0": (0, 0, 0.0),
    "C1": (1, 30, 0.0),
    "C2": (1, 60, 0.0),
    "C3": (2, 0, 0.0),
    "C4": (1, 0, 5.0),
    "C5": (1, 0, 10.0),
    "C6": (2, 30, 5.0),
    "C7": (3, 30, 5.0),
}


def select_candidate(candidate_metrics: dict[str, dict[str, Any]]) -> str:
    """Select exactly one candidate using only pooled design-set metrics."""
    if set(candidate_metrics) != set(_COMPLEXITY):
        raise ValueError("Selection requires metrics for all eight registered candidates.")
    c0_detected = candidate_metrics["C0"]["pooled"]["detected_windows"]
    eligible = [
        candidate_id
        for candidate_id, result in candidate_metrics.items()
        if result["pooled"]["detected_windows"] >= c0_detected
    ]
    if not eligible:
        raise ValueError("No candidate meets the design detection eligibility rule.")
    minimum_minutes = min(
        candidate_metrics[candidate_id]["pooled"]["false_alarm_minutes_per_hour"]
        for candidate_id in eligible
    )
    tied = [
        candidate_id
        for candidate_id in eligible
        if math.isclose(
            candidate_metrics[candidate_id]["pooled"]["false_alarm_minutes_per_hour"],
            minimum_minutes,
            rel_tol=0.0,
            abs_tol=1e-12,
        )
    ]
    return min(tied, key=lambda candidate_id: (*_COMPLEXITY[candidate_id], candidate_id))


def _load_series(
    protocol: dict[str, Any],
    series_keys: list[str],
) -> tuple[list[tuple[NabSeries, list[DecisionPoint]]], dict[str, str]]:
    data_directory = ROOT / protocol["source"]["directory"]
    windows_path = data_directory / protocol["source"]["labels"]
    window_hash = hashlib.sha256(windows_path.read_bytes()).hexdigest()
    results: list[tuple[NabSeries, list[DecisionPoint]]] = []
    hashes = {protocol["source"]["labels"]: window_hash}
    for series_key in series_keys:
        series_path = data_directory / Path(series_key).name
        series = load_nab_series(series_path, windows_path, series_key)
        results.append((series, _series_points(series)))
        hashes[series_key] = hashlib.sha256(series_path.read_bytes()).hexdigest()
    return results, hashes


def _series_metadata(series: NabSeries) -> dict[str, Any]:
    return {
        "series_key": series.series_key,
        "mapped_metric": "cpu",
        "source_sample_count": series.source_sample_count,
        "resampled_sample_count": len(series.values),
        "source_cadence_seconds": series.source_cadence_seconds,
        "resampled_start_utc": series.timestamps[0].isoformat(),
        "resampled_end_utc": series.timestamps[-1].isoformat(),
        "labeled_windows": len(series.anomaly_windows),
    }


def _design_stage() -> dict[str, Any]:
    protocol, protocol_sha256 = _read_protocol()
    series_points, source_hashes = _load_series(
        protocol, protocol["splits"]["design"]
    )
    candidates = _candidate_metrics(series_points)
    selected = select_candidate(candidates)
    selected_metrics = candidates[selected]["pooled"]
    payload = {
        "protocol_id": protocol["protocol_id"],
        "protocol_sha256": protocol_sha256,
        "split": "design",
        "series": [_series_metadata(series) for series, _ in series_points],
        "source_sha256": source_hashes,
        "candidate_results": candidates,
        "selection": {
            "selected_candidate": selected,
            "rule": protocol["selection"],
            "selected_design_metrics": selected_metrics,
            "C0_design_metrics": candidates["C0"]["pooled"],
            "held_out_has_not_been_evaluated": True,
        },
        "limitations": protocol["limitations"],
    }
    freeze = {
        "protocol_id": protocol["protocol_id"],
        "protocol_sha256": protocol_sha256,
        "selection_rule": protocol["selection"],
        "selected_candidate": selected,
        "selected_design_metrics": selected_metrics,
        "C0_design_metrics": candidates["C0"]["pooled"],
        "design_series": protocol["splits"]["design"],
        "held_out_series": protocol["splits"]["held_out"],
        "held_out_has_not_been_evaluated": True,
    }
    _write_json_new(SELECTION_PATH, freeze)
    _write_json_new(ROOT / protocol["deliverables"]["design_report_json"], payload)
    _write_markdown_new(
        ROOT / protocol["deliverables"]["design_report_markdown"],
        _render_design_markdown(payload),
    )
    return payload


def _read_selection(protocol: dict[str, Any], protocol_sha256: str) -> dict[str, Any]:
    freeze = json.loads(SELECTION_PATH.read_text(encoding="utf-8"))
    if (
        freeze.get("protocol_sha256") != protocol_sha256
        or freeze.get("protocol_id") != protocol["protocol_id"]
        or freeze.get("held_out_has_not_been_evaluated") is not True
        or freeze.get("selected_candidate") not in _COMPLEXITY
        or freeze.get("design_series") != protocol["splits"]["design"]
        or freeze.get("held_out_series") != protocol["splits"]["held_out"]
    ):
        raise ValueError("Selection freeze does not match the frozen protocol.")
    return freeze


def _synthetic_comparison(
    selected_candidate: str,
    protocol_sha256: str,
) -> dict[str, Any]:
    from telemetry import phase11_18_scenario_evaluation as scenario

    scenario_path = ROOT / "reports" / "phase11_18_scenario_protocol_20261201.json"
    scenario_bytes = scenario_path.read_bytes()
    scenario_hash = hashlib.sha256(scenario_bytes).hexdigest()
    if scenario_hash != SCENARIO_PROTOCOL_SHA256:
        raise ValueError("Frozen synthetic scenario protocol hash does not match.")
    scenario_protocol, _ = scenario._read_protocol(scenario_path)
    targets, metadata = scenario.generate_scenario_targets(scenario_protocol, "test")
    features = scenario._build_features(targets, scenario_protocol, window_sizes=[60])
    current_setting = scenario.Setting(4.0, 60, 10)
    current = scenario.evaluate_setting(targets, features, current_setting)

    selected_features: dict[tuple[str, str, int], list[Any]] = {}
    for target in targets:
        for metric in scenario.METRICS:
            key = (target.case_id, metric, 60)
            original = features[key]
            points: list[DecisionPoint] = []
            for feature in original:
                end = feature.evaluation_offset_seconds + 1
                start = end - 60
                values = target.bucket.values[metric][start:end]
                references = target.references[metric]
                reference_means = [
                    statistics.fmean(reference[start:end])
                    for reference in references
                ]
                reference_median = statistics.median(reference_means)
                target_mean = statistics.fmean(float(value) for value in values)
                signed_score = feature.score * (
                    1 if feature.direction == "HIGH" else -1
                )
                points.append(
                    DecisionPoint(
                        timestamp=feature.evaluation_offset_seconds,
                        slot_index=0,
                        signed_score=signed_score,
                        longest_abnormal_run_seconds=feature.longest_abnormal_run_seconds,
                        target_window_mean=target_mean,
                        reference_window_median=reference_median,
                    )
                )
            decisions = candidate_decisions(points, selected_candidate)
            selected_features[key] = [
                scenario.WindowFeature(
                    start_offset_seconds=feature.start_offset_seconds,
                    evaluation_offset_seconds=feature.evaluation_offset_seconds,
                    score=1.0 if fired else 0.0,
                    direction=feature.direction,
                    longest_abnormal_run_seconds=1 if fired else 0,
                )
                for feature, fired in zip(original, decisions, strict=True)
            ]

    selected = scenario.evaluate_setting(
        targets,
        selected_features,
        scenario.Setting(0.5, 60, 1),
    )
    current_groups = {
        (row["scenario_type"], row["metric"]): row
        for row in current["by_scenario_type_and_metric"]
    }
    selected_groups = {
        (row["scenario_type"], row["metric"]): row
        for row in selected["by_scenario_type_and_metric"]
    }
    regressions = []
    for key in sorted(set(current_groups) | set(selected_groups)):
        baseline = current_groups.get(key)
        candidate = selected_groups.get(key)
        baseline_misses = baseline["fn"] if baseline else 0
        candidate_misses = candidate["fn"] if candidate else 0
        baseline_delay = (
            baseline["mean_detection_delay_seconds"] if baseline else None
        )
        candidate_delay = (
            candidate["mean_detection_delay_seconds"] if candidate else None
        )
        if candidate_misses > baseline_misses or (
            candidate_delay is not None
            and baseline_delay is not None
            and candidate_delay > baseline_delay
        ):
            regressions.append(
                {
                    "scenario_type": key[0],
                    "metric": key[1],
                    "C0_missed_events": baseline_misses,
                    "selected_missed_events": candidate_misses,
                    "C0_mean_detection_delay_seconds": baseline_delay,
                    "selected_mean_detection_delay_seconds": candidate_delay,
                }
            )
    return {
        "protocol_id": scenario_protocol["protocol_id"],
        "protocol_sha256": scenario_hash,
        "split": "test",
        "dataset": {
            key: value
            for key, value in metadata.items()
            if key != "reference_dates_by_target"
        },
        "C0": _synthetic_metrics(current),
        "selected": {
            "candidate_id": selected_candidate,
            **_synthetic_metrics(selected),
        },
        "regressions_by_scenario_and_metric": regressions,
        "any_miss_regression": selected["fn_events"] > current["fn_events"],
        "any_detection_delay_regression": (
            selected["mean_detection_delay_seconds"] is not None
            and current["mean_detection_delay_seconds"] is not None
            and selected["mean_detection_delay_seconds"]
            > current["mean_detection_delay_seconds"]
        ),
        "informational_only": True,
        "false_alarm_reduction_protocol_sha256": protocol_sha256,
    }


def _synthetic_metrics(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "tp_events": result["tp_events"],
        "fn_events": result["fn_events"],
        "false_alarm_episodes": result["false_alarm_episodes"],
        "mean_detection_delay_seconds": result["mean_detection_delay_seconds"],
        "eligible_metric_hours": result["eligible_metric_hours"],
    }


def _held_out_stage() -> dict[str, Any]:
    protocol, protocol_sha256 = _read_protocol()
    freeze = _read_selection(protocol, protocol_sha256)
    selected_candidate = freeze["selected_candidate"]

    synthetic = _synthetic_comparison(selected_candidate, protocol_sha256)
    series_points, source_hashes = _load_series(
        protocol, protocol["splits"]["held_out"]
    )
    candidates = {
        candidate_id: _one_candidate_metrics(series_points, candidate_id)
        for candidate_id in dict.fromkeys(("C0", selected_candidate))
    }
    current = candidates["C0"]["pooled"]
    selected = candidates[selected_candidate]["pooled"]
    episodes_reduced = (
        selected["false_alarm_episodes_per_hour"] is not None
        and current["false_alarm_episodes_per_hour"] is not None
        and selected["false_alarm_episodes_per_hour"]
        <= current["false_alarm_episodes_per_hour"] * 0.75
    )
    minutes_reduced = (
        selected["false_alarm_minutes_per_hour"] is not None
        and current["false_alarm_minutes_per_hour"] is not None
        and selected["false_alarm_minutes_per_hour"]
        <= current["false_alarm_minutes_per_hour"] * 0.75
    )
    detections_preserved = selected["detected_windows"] >= current["detected_windows"]
    success = episodes_reduced and minutes_reduced and detections_preserved
    payload = {
        "protocol_id": protocol["protocol_id"],
        "protocol_sha256": protocol_sha256,
        "split": "held_out",
        "selection_freeze": {
            "selected_candidate": selected_candidate,
            "selected_design_metrics": freeze["selected_design_metrics"],
            "C0_design_metrics": freeze["C0_design_metrics"],
        },
        "series": [_series_metadata(series) for series, _ in series_points],
        "source_sha256": source_hashes,
        "C0": {
            "pooled": current,
            "per_series": candidates["C0"]["per_series"],
        },
        "selected": {
            "candidate_id": selected_candidate,
            "pooled": selected,
            "per_series": candidates[selected_candidate]["per_series"],
        },
        "held_out_success_checks": {
            "episodes_per_hour_reduced_by_at_least_25_percent": episodes_reduced,
            "minutes_per_hour_reduced_by_at_least_25_percent": minutes_reduced,
            "detected_windows_at_least_C0": detections_preserved,
            "success": success,
        },
        "procedural_deviation": None,
        "synthetic_regression": synthetic,
        "conclusion": (
            f"{selected_candidate} meets all pre-registered held-out criteria; "
            "this supports only a separate future opt-in configuration proposal, "
            "not a default or detector change."
            if success
            else "No change recommended: the selected candidate did not meet every "
            "pre-registered held-out success criterion."
        ),
        "limitations": protocol["limitations"],
    }
    _write_json_new(ROOT / protocol["deliverables"]["held_out_report_json"], payload)
    _write_markdown_new(
        ROOT / protocol["deliverables"]["held_out_report_markdown"],
        _render_held_out_markdown(payload),
    )
    return payload


def _write_json_new(path: Path, payload: dict[str, Any]) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(payload, file, indent=2, sort_keys=True, allow_nan=False)
        file.write("\n")


def _write_markdown_new(path: Path, content: str) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(content)


def _render_design_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# False-Alarm Reduction: Design Results",
        "",
        f"Protocol `{report['protocol_id']}`; SHA-256 `{report['protocol_sha256']}`.",
        "The fixed design split was evaluated first; the selected candidate was frozen before held-out data was loaded.",
        "",
        "## Pooled design metrics",
        "",
        "| Candidate | False-alarm episodes/hour | False-alarm minutes/hour | Detected / total windows |",
        "|---|---:|---:|---:|",
    ]
    for candidate_id, result in report["candidate_results"].items():
        metrics = result["pooled"]
        lines.append(
            f"| {candidate_id} | {metrics['false_alarm_episodes_per_hour']:.4f} | "
            f"{metrics['false_alarm_minutes_per_hour']:.4f} | "
            f"{metrics['detected_windows']} / {metrics['labeled_windows']} |"
        )
    lines.extend(["", "## Per-series design metrics", ""])
    lines.extend(_render_series_tables(report["candidate_results"]))
    lines.extend(
        [
            "",
            "## Frozen selection",
            "",
            f"Selected **{report['selection']['selected_candidate']}** using design data only. "
            "See the selection freeze JSON for the rule and exact selected metrics.",
            "",
            "## Limitations",
            "",
        ]
    )
    lines.extend(f"- {item}" for item in report["limitations"])
    return "\n".join(lines) + "\n"


def _render_series_tables(candidates: dict[str, Any]) -> list[str]:
    lines = [
        "| Candidate | Series | False-alarm episodes/hour | False-alarm minutes/hour | Detected / total windows |",
        "|---|---|---:|---:|---:|",
    ]
    for candidate_id, result in candidates.items():
        for row in result["per_series"]:
            lines.append(
                f"| {candidate_id} | {row['series_key']} | "
                f"{row['false_alarm_episodes_per_hour']:.4f} | "
                f"{row['false_alarm_minutes_per_hour']:.4f} | "
                f"{row['detected_windows']} / {row['labeled_windows']} |"
            )
    return lines


def _render_held_out_markdown(report: dict[str, Any]) -> str:
    current = report["C0"]["pooled"]
    selected = report["selected"]["pooled"]
    synthetic = report["synthetic_regression"]
    lines = [
        "# False-Alarm Reduction: Held-Out Results",
        "",
        f"Protocol `{report['protocol_id']}`; SHA-256 `{report['protocol_sha256']}`.",
        f"Frozen design selection: **{report['selection_freeze']['selected_candidate']}**.",
        "All nine source series had prior aggregate evaluation exposure; this split is not blind.",
        "",
        "## Pooled held-out comparison",
        "",
        "| Candidate | False-alarm episodes/hour | False-alarm minutes/hour | Detected / total windows |",
        "|---|---:|---:|---:|",
        f"| C0 | {current['false_alarm_episodes_per_hour']:.4f} | "
        f"{current['false_alarm_minutes_per_hour']:.4f} | "
        f"{current['detected_windows']} / {current['labeled_windows']} |",
        f"| {report['selected']['candidate_id']} | "
        f"{selected['false_alarm_episodes_per_hour']:.4f} | "
        f"{selected['false_alarm_minutes_per_hour']:.4f} | "
        f"{selected['detected_windows']} / {selected['labeled_windows']} |",
        "",
        "## Per-series held-out comparison",
        "",
        "| Series | C0 episodes/hour | Selected episodes/hour | C0 minutes/hour | Selected minutes/hour | C0 windows | Selected windows |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    selected_rows = {
        row["series_key"]: row for row in report["selected"]["per_series"]
    }
    for row in report["C0"]["per_series"]:
        candidate = selected_rows[row["series_key"]]
        lines.append(
            f"| {row['series_key']} | {row['false_alarm_episodes_per_hour']:.4f} | "
            f"{candidate['false_alarm_episodes_per_hour']:.4f} | "
            f"{row['false_alarm_minutes_per_hour']:.4f} | "
            f"{candidate['false_alarm_minutes_per_hour']:.4f} | "
            f"{row['detected_windows']}/{row['labeled_windows']} | "
            f"{candidate['detected_windows']}/{candidate['labeled_windows']} |"
        )
    lines.extend(
        [
            "",
            "## Frozen synthetic scenario comparison",
            "",
            f"C0: {synthetic['C0']['tp_events']} detected, "
            f"{synthetic['C0']['fn_events']} missed; mean detection delay "
            f"{_format_optional(synthetic['C0']['mean_detection_delay_seconds'])} s.",
            f"Selected: {synthetic['selected']['tp_events']} detected, "
            f"{synthetic['selected']['fn_events']} missed; mean detection delay "
            f"{_format_optional(synthetic['selected']['mean_detection_delay_seconds'])} s.",
            f"Any miss regression: **{synthetic['any_miss_regression']}**. "
            f"Any mean-delay regression: **{synthetic['any_detection_delay_regression']}**. "
            "Informational, irrespective of held-out success.",
            "",
            "## Conclusion",
            "",
            report["conclusion"],
            "",
            "## Limitations",
            "",
        ]
    )
    lines.extend(f"- {item}" for item in report["limitations"])
    return "\n".join(lines) + "\n"


def _format_optional(value: float | None) -> str:
    return f"{value:.2f}" if value is not None else "n/a"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("design", "held-out"), required=True)
    arguments = parser.parse_args(argv)
    result = _design_stage() if arguments.stage == "design" else _held_out_stage()
    if arguments.stage == "design":
        print(
            f"Selected {result['selection']['selected_candidate']} using design data only."
        )
    else:
        print(result["conclusion"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
