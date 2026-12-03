"""Frozen Phase 11.18 evaluation on pinned NAB CPU time series."""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
from typing import Any

from telemetry.phase11_18_detector import PHASE11_18_CONFIG, _median_and_scale

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROTOCOL = ROOT / "reports" / "phase11_18_real_data_protocol_20261203.json"
SLOT_SECONDS = PHASE11_18_CONFIG.bucket_seconds
STRIDE_SECONDS = PHASE11_18_CONFIG.cadence_seconds
REFERENCE_COUNT = PHASE11_18_CONFIG.reference_count
ALARM_EPISODE_GAP_SECONDS = 120


@dataclass(frozen=True)
class LabelWindow:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class NabSeries:
    series_key: str
    timestamps: tuple[datetime, ...]
    values: tuple[float, ...]
    anomaly_windows: tuple[LabelWindow, ...]
    source_sample_count: int
    source_cadence_seconds: float


@dataclass(frozen=True)
class Setting:
    threshold: float
    window_seconds: int
    persistence_seconds: int


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace(" ", "T"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def load_nab_series(
    csv_path: Path,
    windows_path: Path,
    series_key: str,
) -> NabSeries:
    """Load one NAB CSV, its official anomaly windows, and forward-fill to 1 Hz."""
    with windows_path.open(encoding="utf-8") as file:
        windows_by_series = json.load(file)
    if not isinstance(windows_by_series, dict) or series_key not in windows_by_series:
        raise ValueError(f"NAB anomaly windows do not contain {series_key!r}.")

    raw_windows = windows_by_series[series_key]
    if not isinstance(raw_windows, list):
        raise ValueError(f"NAB anomaly windows for {series_key!r} must be a list.")
    anomaly_windows: list[LabelWindow] = []
    for raw_window in raw_windows:
        if not isinstance(raw_window, list) or len(raw_window) != 2:
            raise ValueError(f"Invalid anomaly window for {series_key!r}: {raw_window!r}.")
        start, end = (_parse_utc(value) for value in raw_window)
        if start > end:
            raise ValueError(f"Anomaly window starts after it ends for {series_key!r}.")
        anomaly_windows.append(LabelWindow(start, end))

    source_timestamps: list[datetime] = []
    source_values: list[float] = []
    with csv_path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None or not {"timestamp", "value"}.issubset(reader.fieldnames):
            raise ValueError(f"{csv_path} must contain timestamp and value columns.")
        for line_number, row in enumerate(reader, start=2):
            try:
                timestamp = _parse_utc(row["timestamp"])
                value = float(row["value"])
            except (TypeError, ValueError) as error:
                raise ValueError(f"Invalid NAB sample at {csv_path}:{line_number}.") from error
            if not math.isfinite(value):
                raise ValueError(f"Non-finite NAB value at {csv_path}:{line_number}.")
            if source_timestamps and timestamp <= source_timestamps[-1]:
                raise ValueError(f"NAB timestamps must be strictly increasing in {csv_path}.")
            source_timestamps.append(timestamp)
            source_values.append(value)
    if len(source_timestamps) < 2:
        raise ValueError(f"{csv_path} must contain at least two samples.")

    intervals = [
        (right - left).total_seconds()
        for left, right in zip(source_timestamps, source_timestamps[1:])
    ]
    if any(interval <= 0 or not interval.is_integer() for interval in intervals):
        raise ValueError(f"NAB sample intervals must be positive whole seconds in {csv_path}.")
    cadence = float(statistics.median(intervals))

    timestamps: list[datetime] = []
    values: list[float] = []
    sample_index = 0
    current_time = source_timestamps[0]
    last_time = source_timestamps[-1]
    current_value = source_values[0]
    while current_time <= last_time:
        while (
            sample_index + 1 < len(source_timestamps)
            and source_timestamps[sample_index + 1] <= current_time
        ):
            sample_index += 1
            current_value = source_values[sample_index]
        timestamps.append(current_time)
        values.append(current_value)
        current_time += timedelta(seconds=1)

    return NabSeries(
        series_key=series_key,
        timestamps=tuple(timestamps),
        values=tuple(values),
        anomaly_windows=tuple(anomaly_windows),
        source_sample_count=len(source_timestamps),
        source_cadence_seconds=cadence,
    )


def _prefix_sums(values: list[float]) -> list[float]:
    result = [0.0]
    for value in values:
        result.append(result[-1] + value)
    return result


def _setting_alarms(
    target: list[float],
    reference_prefixes: list[list[float]],
    point_centers: list[float],
    point_scales: list[float],
    setting: Setting,
) -> list[bool]:
    target_prefix = _prefix_sums(target)
    result: list[bool] = []
    for evaluation_offset in range(
        setting.window_seconds,
        SLOT_SECONDS,
        STRIDE_SECONDS,
    ):
        start = evaluation_offset - setting.window_seconds + 1
        end = evaluation_offset + 1
        target_mean = (
            target_prefix[end] - target_prefix[start]
        ) / setting.window_seconds
        reference_means = [
            (prefix[end] - prefix[start]) / setting.window_seconds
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
        result.append(
            abs(signed_score) >= setting.threshold
            and longest_run >= setting.persistence_seconds
        )
    return result


def _window_overlaps_slot(window: LabelWindow, slot_start: datetime) -> bool:
    slot_end = slot_start + timedelta(seconds=SLOT_SECONDS - 1)
    return window.start <= slot_end and window.end >= slot_start


def _summarize_setting(
    series: NabSeries,
    setting: Setting,
    decisions: list[tuple[datetime, bool]],
    skipped_target_slots: int,
    reference_target_slots: int,
) -> dict[str, Any]:
    normal_exposure_decisions = 0
    false_alarm_times: list[datetime] = []
    in_window_alarm_times: list[datetime] = []
    for timestamp, alarm in decisions:
        inside_window = any(
            window.start <= timestamp <= window.end
            for window in series.anomaly_windows
        )
        if inside_window:
            if alarm:
                in_window_alarm_times.append(timestamp)
        else:
            normal_exposure_decisions += 1
            if alarm:
                false_alarm_times.append(timestamp)

    episodes = 0
    previous: datetime | None = None
    for timestamp in false_alarm_times:
        if (
            previous is None
            or (timestamp - previous).total_seconds() > ALARM_EPISODE_GAP_SECONDS
        ):
            episodes += 1
        previous = timestamp

    label_results = []
    delays: list[float] = []
    for window in series.anomaly_windows:
        matched = [
            timestamp
            for timestamp in in_window_alarm_times
            if window.start <= timestamp <= window.end
        ]
        delay = (min(matched) - window.start).total_seconds() if matched else None
        if delay is not None:
            delays.append(delay)
        label_results.append(
            {
                "start_utc": window.start.isoformat(),
                "end_utc": window.end.isoformat(),
                "detected": bool(matched),
                "first_detection_utc": min(matched).isoformat() if matched else None,
                "time_to_detect_seconds": delay,
            }
        )

    detected = len(delays)
    exposure_hours = (
        normal_exposure_decisions * STRIDE_SECONDS / 3600
    )
    return {
        "setting": asdict(setting),
        "false_alarm_decisions_outside_windows": len(false_alarm_times),
        "false_alarm_episodes_outside_windows": episodes,
        "normal_exposure_decisions": normal_exposure_decisions,
        "normal_exposure_hours": exposure_hours,
        "false_alarms_per_hour": (
            episodes / exposure_hours if exposure_hours else None
        ),
        "alarm_decisions_inside_windows": len(in_window_alarm_times),
        "labeled_windows": len(series.anomaly_windows),
        "detected_windows": detected,
        "missed_windows": len(series.anomaly_windows) - detected,
        "window_recall": (
            detected / len(series.anomaly_windows) if series.anomaly_windows else None
        ),
        "time_to_detect_seconds": {
            "mean": statistics.fmean(delays) if delays else None,
            "median": statistics.median(delays) if delays else None,
            "min": min(delays) if delays else None,
            "max": max(delays) if delays else None,
        },
        "labeled_window_results": label_results,
        "pseudo_slots_with_references": reference_target_slots,
        "pseudo_slots_skipped_for_insufficient_references": skipped_target_slots,
    }


def evaluate_series(
    series: NabSeries,
    settings: dict[str, Setting],
) -> dict[str, Any]:
    """Evaluate the frozen settings once against each eligible pseudo-slot."""
    slot_count = len(series.values) // SLOT_SECONDS
    windows_by_setting: dict[str, list[tuple[datetime, bool]]] = {
        name: [] for name in settings
    }
    clean_slots: list[int] = []
    skipped_target_slots = 0
    reference_target_slots = 0

    for slot_index in range(slot_count):
        slot_start = series.timestamps[slot_index * SLOT_SECONDS]
        slot_is_labeled = any(
            _window_overlaps_slot(window, slot_start)
            for window in series.anomaly_windows
        )
        if slot_index < REFERENCE_COUNT:
            if not slot_is_labeled:
                clean_slots.append(slot_index)
            skipped_target_slots += 1
            continue

        reference_indices = [
            index
            for index in reversed(clean_slots)
            if index < slot_index
        ][:REFERENCE_COUNT]
        if len(reference_indices) < REFERENCE_COUNT:
            skipped_target_slots += 1
            if not slot_is_labeled:
                clean_slots.append(slot_index)
            continue

        reference_target_slots += 1
        offset = slot_index * SLOT_SECONDS
        target_values = list(series.values[offset:offset + SLOT_SECONDS])
        reference_values = [
            list(
                series.values[
                    reference_index * SLOT_SECONDS:
                    (reference_index + 1) * SLOT_SECONDS
                ]
            )
            for reference_index in reference_indices
        ]
        reference_prefixes = [_prefix_sums(reference) for reference in reference_values]
        point_centers: list[float] = []
        point_scales: list[float] = []
        for sample_offset in range(SLOT_SECONDS):
            center, scale = _median_and_scale(
                [reference[sample_offset] for reference in reference_values],
                scale_floor=PHASE11_18_CONFIG.scale_floors["cpu"],
            )
            point_centers.append(center)
            point_scales.append(scale)
        slot_alarms = {
            name: _setting_alarms(
                target_values,
                reference_prefixes,
                point_centers,
                point_scales,
                setting,
            )
            for name, setting in settings.items()
        }
        for name, alarms in slot_alarms.items():
            first_evaluation_offset = settings[name].window_seconds
            for decision_index, alarm in enumerate(alarms):
                evaluation_offset = first_evaluation_offset + decision_index * STRIDE_SECONDS
                timestamp = series.timestamps[offset + evaluation_offset]
                windows_by_setting[name].append((timestamp, alarm))
        if not slot_is_labeled:
            clean_slots.append(slot_index)

    return {
        "series_key": series.series_key,
        "mapped_metric": "cpu",
        "source_sample_count": series.source_sample_count,
        "resampled_sample_count": len(series.values),
        "source_cadence_seconds": series.source_cadence_seconds,
        "resampled_start_utc": series.timestamps[0].isoformat(),
        "resampled_end_utc": series.timestamps[-1].isoformat(),
        "complete_pseudo_slots": slot_count,
        "labeled_windows_total": len(series.anomaly_windows),
        "settings": {
            name: _summarize_setting(
                series,
                setting,
                windows_by_setting[name],
                skipped_target_slots,
                reference_target_slots,
            )
            for name, setting in settings.items()
        },
    }


def _render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Phase 11.18 Real-Data Evaluation",
        "",
        f"Protocol `{report['protocol_id']}`; NAB commit `{report['source']['commit']}`.",
        "CPU time series only. Network and request-latency series were not mapped to CPU.",
        "",
        "## Per-series results",
        "",
        "| Series | Setting | FP episodes | Normal hours | False alarms/hour | In-window alarms | Detected windows | Missed windows | Recall | Mean detection delay (s) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for item in report["series_results"]:
        for name, metrics in item["settings"].items():
            delays = metrics["time_to_detect_seconds"]
            rate = metrics["false_alarms_per_hour"]
            rate_text = f"{rate:.3f}" if rate is not None else "n/a"
            lines.append(
                f"| {item['series_key']} | {name} | "
                f"{metrics['false_alarm_episodes_outside_windows']} | "
                f"{metrics['normal_exposure_hours']:.2f} | "
                f"{rate_text} | {metrics['alarm_decisions_inside_windows']} | "
                f"{metrics['detected_windows']}/{metrics['labeled_windows']} | "
                f"{metrics['missed_windows']} | "
                f"{metrics['window_recall'] if metrics['window_recall'] is not None else 'n/a'} | "
                f"{delays['mean'] if delays['mean'] is not None else 'n/a'} |"
            )
    lines.extend(["", "## Conclusion", "", report["conclusion"], "", "## Method and limitations", ""])
    lines.extend(f"- {item}" for item in report["limitations"])
    lines.extend(
        [
            "",
            "Downloaded source hashes and license are recorded in "
            "[the provenance record](../docs/phase11_18_real_data_sources_20261203.md).",
            "",
        ]
    )
    return "\n".join(lines)


def run_evaluation(protocol_path: Path = DEFAULT_PROTOCOL) -> dict[str, Any]:
    raw_protocol = protocol_path.read_bytes()
    protocol = json.loads(raw_protocol)
    if protocol.get("frozen_before_execution") is not True:
        raise ValueError("The evaluation protocol must be frozen before execution.")
    protocol_sha256 = hashlib.sha256(raw_protocol).hexdigest()
    data_directory = ROOT / protocol["deliverables"]["download_directory"]
    windows_path = data_directory / "combined_windows.json"
    settings = {
        name: Setting(**value)
        for name, value in protocol["settings"].items()
        if name in ("current", "scenario_selected")
    }
    series_results = []
    for series_key in protocol["source"]["series"]:
        series = load_nab_series(
            data_directory / Path(series_key).name,
            windows_path,
            series_key.removeprefix("data/"),
        )
        series_results.append(evaluate_series(series, settings))

    aggregate_settings: dict[str, dict[str, Any]] = {}
    for setting_name in settings:
        rows = [result["settings"][setting_name] for result in series_results]
        episodes = sum(row["false_alarm_episodes_outside_windows"] for row in rows)
        exposure = sum(row["normal_exposure_hours"] for row in rows)
        labeled_windows = sum(row["labeled_windows"] for row in rows)
        detected_windows = sum(row["detected_windows"] for row in rows)
        aggregate_settings[setting_name] = {
            "false_alarm_episodes_outside_windows": episodes,
            "normal_exposure_hours": exposure,
            "false_alarms_per_hour": episodes / exposure if exposure else None,
            "labeled_windows": labeled_windows,
            "detected_windows": detected_windows,
            "missed_windows": labeled_windows - detected_windows,
            "window_recall": (
                detected_windows / labeled_windows if labeled_windows else None
            ),
        }
    conclusion = (
        f"Across {len(series_results)} CPU series, the pooled outside-window false-alarm "
        f"rates were {aggregate_settings['current']['false_alarms_per_hour']:.3f} "
        f"episodes/hour for current defaults and "
        f"{aggregate_settings['scenario_selected']['false_alarms_per_hour']:.3f} "
        "episodes/hour for the frozen scenario-selected setting. "
        "Treat this as a descriptive external-data check, not an acceptance result or "
        "evidence to change defaults."
    )
    report = {
        "protocol_id": protocol["protocol_id"],
        "protocol_sha256": protocol_sha256,
        "source": protocol["source"],
        "source_sha256": {
            name: hashlib.sha256((data_directory / Path(name).name).read_bytes()).hexdigest()
            for name in protocol["source"]["series"]
        }
        | {
            "labels/combined_windows.json": hashlib.sha256(
                windows_path.read_bytes()
            ).hexdigest()
        },
        "metric_mapping": protocol["mapping"],
        "settings": {name: asdict(value) for name, value in settings.items()},
        "aggregate_settings": aggregate_settings,
        "series_results": series_results,
        "conclusion": conclusion,
        "limitations": protocol["limitations"],
    }

    json_path = ROOT / protocol["deliverables"]["json"]
    markdown_path = ROOT / protocol["deliverables"]["markdown"]
    if json_path.exists() or markdown_path.exists():
        raise FileExistsError("Real-data report output already exists; refusing to overwrite.")
    json_path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(_render_markdown(report), encoding="utf-8", newline="\n")
    return report


if __name__ == "__main__":
    result = run_evaluation()
    print(result["conclusion"])
