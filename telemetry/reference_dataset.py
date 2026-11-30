"""Generate and validate an isolated, versioned clean telemetry reference set."""

import argparse
import csv
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import random
import re
import statistics
import sys
from typing import Any, Iterator

from telemetry.config import parse_market_sessions
from telemetry.generator import INDIA_TIMEZONE, TelemetrySample, generate_sample

DATASET_VERSION = "reference_v1"
DEFAULT_SEED = 3402
DEFAULT_START_DATE = date(2026, 10, 19)
DEFAULT_DAYS = 14
DEFAULT_INTERVAL_SECONDS = 60
DEFAULT_OUTPUT = Path("data") / DATASET_VERSION
CSV_FILENAME = "samples.csv"
MANIFEST_FILENAME = "manifest.json"
CSV_FIELDS = (
    "timestamp_utc",
    "source_label",
    "cpu_utilization_pct",
    "ram_utilization_pct",
    "transaction_throughput_tps",
    "workload_context_json",
)
MARKET_SESSIONS = parse_market_sessions("09:15-15:30")
SESSION_CATEGORIES = (
    "opening",
    "midday",
    "closing",
    "weekday_off_session",
    "weekend",
)
BOUNDARIES = (
    (time(9, 15), "opening", "weekday_market_session"),
    (time(10, 0), "midday", "weekday_market_session"),
    (time(14, 30), "closing", "weekday_market_session"),
    (time(15, 30), "weekday_off_session", "weekday_off_session"),
)


@dataclass(frozen=True)
class ReferenceDatasetSettings:
    seed: int = DEFAULT_SEED
    start_date_local: date = DEFAULT_START_DATE
    days: int = DEFAULT_DAYS
    sample_interval_seconds: int = DEFAULT_INTERVAL_SECONDS
    dataset_version: str = DATASET_VERSION

    def as_manifest(self) -> dict[str, Any]:
        values = asdict(self)
        values["start_date_local"] = self.start_date_local.isoformat()
        return {
            **values,
            "timezone": "Asia/Kolkata",
            "market_sessions": "09:15-15:30",
            "timestamp_range": "start-inclusive, end-exclusive",
        }


def _validate_settings(settings: ReferenceDatasetSettings) -> None:
    if re.fullmatch(r"reference_v[1-9][0-9]*", settings.dataset_version) is None:
        raise ValueError("dataset_version must use the reference_vN naming scheme.")
    if settings.start_date_local.weekday() != 0:
        raise ValueError("start_date_local must be a Monday.")
    if settings.days < 14 or settings.days % 7:
        raise ValueError("days must cover at least two complete weeks.")
    interval = settings.sample_interval_seconds
    if interval <= 0 or 86400 % interval:
        raise ValueError("sample_interval_seconds must divide one day evenly.")
    boundary_offsets = (
        9 * 3600 + 15 * 60,
        10 * 3600,
        14 * 3600 + 30 * 60,
        15 * 3600 + 30 * 60,
    )
    if any(offset % interval for offset in boundary_offsets):
        raise ValueError(
            "sample_interval_seconds must land exactly on all session boundaries."
        )


def iter_samples(settings: ReferenceDatasetSettings) -> Iterator[TelemetrySample]:
    """Yield clean normal samples in timestamp order across complete local days."""
    _validate_settings(settings)
    rng = random.Random(settings.seed)
    samples_per_day = 86400 // settings.sample_interval_seconds
    for day_offset in range(settings.days):
        local_midnight = datetime.combine(
            settings.start_date_local + timedelta(days=day_offset),
            time.min,
            tzinfo=INDIA_TIMEZONE,
        )
        for sample_index in range(samples_per_day):
            timestamp = local_midnight + timedelta(
                seconds=sample_index * settings.sample_interval_seconds
            )
            yield generate_sample(timestamp, MARKET_SESSIONS, rng=rng)


def _serialize_samples(settings: ReferenceDatasetSettings) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, lineterminator="\r\n")
    writer.writeheader()
    for sample in iter_samples(settings):
        writer.writerow(_sample_row(sample))
    return output.getvalue().encode("utf-8")


def _sample_row(sample: TelemetrySample) -> dict[str, str]:
    return {
        "timestamp_utc": sample.timestamp.isoformat(),
        "source_label": sample.source_label,
        "cpu_utilization_pct": str(sample.cpu_utilization_pct),
        "ram_utilization_pct": str(sample.ram_utilization_pct),
        "transaction_throughput_tps": str(sample.transaction_throughput_tps),
        "workload_context_json": json.dumps(
            sample.workload_context, sort_keys=True, separators=(",", ":")
        ),
    }


def _round(value: float) -> float:
    return round(value, 3)


def _metric_summary(values: dict[str, list[float]]) -> dict[str, Any]:
    cpu_values = values["cpu"]
    ram_values = values["ram"]
    throughput_values = values["throughput"]
    if not cpu_values:
        return {
            "count": 0,
            "cpu": {"mean": None, "median": None, "mad": None},
            "ram": {"mean": None, "median": None},
            "throughput": {"mean": None, "median": None},
        }
    cpu_median = statistics.median(cpu_values)
    return {
        "count": len(cpu_values),
        "cpu": {
            "mean": _round(statistics.mean(cpu_values)),
            "median": _round(cpu_median),
            "mad": _round(
                statistics.median(abs(value - cpu_median) for value in cpu_values)
            ),
        },
        "ram": {
            "mean": _round(statistics.mean(ram_values)),
            "median": _round(statistics.median(ram_values)),
        },
        "throughput": {
            "mean": _round(statistics.mean(throughput_values)),
            "median": _round(statistics.median(throughput_values)),
        },
    }


def _expected_context(timestamp: datetime, rng: random.Random) -> dict[str, Any]:
    return generate_sample(timestamp, MARKET_SESSIONS, rng=rng).workload_context


def validate_dataset(
    dataset_dir: str | Path, settings: ReferenceDatasetSettings
) -> dict[str, Any]:
    """Compute data quality, workload, boundary, and reproducibility results."""
    _validate_settings(settings)
    dataset_path = Path(dataset_dir)
    csv_path = dataset_path / CSV_FILENAME
    raw_bytes = csv_path.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    expected_digest = hashlib.sha256(_serialize_samples(settings)).hexdigest()

    missing_values = {field: 0 for field in CSV_FIELDS}
    missing_context_values = {
        key: 0
        for key in (
            "timezone",
            "weekday_or_weekend",
            "market_state",
            "market_session",
            "session_phase",
            "workload_profile",
            "anomaly_injected",
        )
    }
    invalid_metrics = {
        "cpu_utilization_pct": 0,
        "ram_utilization_pct": 0,
        "transaction_throughput_tps": 0,
    }
    source_label_values: set[str] = set()
    invalid_source_label_count = 0
    category_counts = {category: 0 for category in SESSION_CATEGORIES}
    weekday_weekend_counts = {"weekday": 0, "weekend": 0}
    grouped = {
        category: {"cpu": [], "ram": [], "throughput": []}
        for category in SESSION_CATEGORIES
    }
    daily = {
        category: {}
        for category in ("opening", "midday", "closing")
    }
    timestamps: list[datetime] = []
    seen_timestamps: set[datetime] = set()
    contexts_by_timestamp: dict[datetime, dict[str, Any]] = {}
    duplicate_timestamp_count = 0
    classification_mismatch_count = 0
    injection_marker_count = 0
    invalid_context_count = 0
    expected_phases: list[str] = []
    actual_phases: list[str] = []
    classification_rng = random.Random(0)
    sample_count = 0

    with csv_path.open("r", encoding="utf-8", newline="") as dataset_file:
        reader = csv.DictReader(dataset_file)
        if reader.fieldnames != list(CSV_FIELDS):
            raise ValueError(f"Unexpected CSV columns in {csv_path}.")
        for row in reader:
            sample_count += 1
            for field in CSV_FIELDS:
                if not row.get(field):
                    missing_values[field] += 1
            source_label = row.get("source_label", "")
            if source_label:
                source_label_values.add(source_label)
            if source_label != "NSE_SIM":
                invalid_source_label_count += 1
            try:
                timestamp = datetime.fromisoformat(row["timestamp_utc"])
                if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                    raise ValueError("timestamp must include a UTC offset")
                timestamp = timestamp.astimezone(timezone.utc)
                timestamps.append(timestamp)
                if timestamp in seen_timestamps:
                    duplicate_timestamp_count += 1
                seen_timestamps.add(timestamp)
            except (TypeError, ValueError):
                timestamp = None

            try:
                context = json.loads(row["workload_context_json"])
                if not isinstance(context, dict):
                    raise ValueError("workload context must be a JSON object")
            except (TypeError, json.JSONDecodeError, ValueError):
                context = {}
                invalid_context_count += 1
            if timestamp is not None:
                contexts_by_timestamp[timestamp] = context

            for key in missing_context_values:
                if key not in context:
                    missing_context_values[key] += 1
            if context.get("anomaly_injected") is not False:
                injection_marker_count += 1
            if "demo_injection_id" in context:
                injection_marker_count += 1

            if timestamp is not None:
                local_timestamp = timestamp.astimezone(INDIA_TIMEZONE)
                calendar_type = (
                    "weekend" if local_timestamp.weekday() >= 5 else "weekday"
                )
                weekday_weekend_counts[calendar_type] += 1
                expected_context = _expected_context(timestamp, classification_rng)
                compare_keys = (
                    "timezone",
                    "weekday_or_weekend",
                    "market_state",
                    "market_session",
                    "session_phase",
                    "workload_profile",
                )
                if any(
                    context.get(key) != expected_context[key]
                    for key in compare_keys
                ):
                    classification_mismatch_count += 1
                phase = str(context.get("session_phase", ""))
                expected_phase = str(expected_context["session_phase"])
                actual_phases.append(phase)
                expected_phases.append(expected_phase)
                if phase in category_counts:
                    category_counts[phase] += 1
                elif phase not in ("weekday_market_session",):
                    classification_mismatch_count += 1
                if phase in grouped:
                    values = grouped[phase]
                elif phase == "weekday_market_session":
                    values = grouped["midday"]
                else:
                    values = None

                metric_values: dict[str, float] = {}
                for name, lower, upper in (
                    ("cpu_utilization_pct", 0, 100),
                    ("ram_utilization_pct", 0, 100),
                    ("transaction_throughput_tps", 0, 10000),
                ):
                    try:
                        metric = float(row[name])
                        if (
                            name == "transaction_throughput_tps"
                            and not metric.is_integer()
                        ):
                            raise ValueError("throughput must be an integer")
                        if not lower <= metric <= upper:
                            raise ValueError("metric outside allowed range")
                        metric_values[name] = metric
                    except (TypeError, ValueError):
                        invalid_metrics[name] += 1

                if values is not None and len(metric_values) == 3:
                    values["cpu"].append(metric_values["cpu_utilization_pct"])
                    values["ram"].append(metric_values["ram_utilization_pct"])
                    values["throughput"].append(
                        metric_values["transaction_throughput_tps"]
                    )
                    if phase in daily:
                        by_date = daily[phase].setdefault(
                            local_timestamp.date().isoformat(),
                            {"cpu": [], "throughput": []},
                        )
                        by_date["cpu"].append(metric_values["cpu_utilization_pct"])
                        by_date["throughput"].append(
                            metric_values["transaction_throughput_tps"]
                        )
            else:
                actual_phases.append("")
                expected_phases.append("")

    expected_sample_count = settings.days * 86400 // settings.sample_interval_seconds
    expected_count_match = sample_count == expected_sample_count
    timestamps_contiguous = (
        len(timestamps) == expected_sample_count
        and all(
            right - left == timedelta(seconds=settings.sample_interval_seconds)
            for left, right in zip(timestamps, timestamps[1:])
        )
    )
    transition_count = sum(
        left != right
        for left, right in zip(actual_phases, actual_phases[1:])
    )
    expected_transition_count = sum(
        left != right
        for left, right in zip(expected_phases, expected_phases[1:])
    )

    weekday_dates = [
        settings.start_date_local + timedelta(days=offset)
        for offset in range(settings.days)
        if (settings.start_date_local + timedelta(days=offset)).weekday() < 5
    ]
    boundary_checks_passed = 0
    boundary_checks_total = 0
    for day in weekday_dates:
        for boundary_time, expected_phase, expected_profile in BOUNDARIES:
            boundary_checks_total += 1
            local_boundary = datetime.combine(day, boundary_time, tzinfo=INDIA_TIMEZONE)
            boundary_utc = local_boundary.astimezone(timezone.utc)
            row_context = contexts_by_timestamp.get(boundary_utc, {})
            if (
                row_context.get("session_phase") == expected_phase
                and row_context.get("workload_profile") == expected_profile
            ):
                boundary_checks_passed += 1

    daily_comparisons: list[dict[str, Any]] = []
    for day in weekday_dates:
        date_key = day.isoformat()
        available = {
            phase: daily[phase].get(date_key)
            for phase in ("opening", "midday", "closing")
        }
        if any(values is None for values in available.values()):
            continue
        opening, midday, closing = (
            available["opening"],
            available["midday"],
            available["closing"],
        )
        assert opening is not None and midday is not None and closing is not None
        daily_comparisons.append(
            {
                "date": date_key,
                "cpu_opening_gt_midday": statistics.mean(opening["cpu"])
                > statistics.mean(midday["cpu"]),
                "cpu_closing_gt_opening": statistics.mean(closing["cpu"])
                > statistics.mean(opening["cpu"]),
                "throughput_opening_gt_midday": statistics.mean(opening["throughput"])
                > statistics.mean(midday["throughput"]),
                "throughput_closing_gt_opening": statistics.mean(closing["throughput"])
                > statistics.mean(opening["throughput"]),
            }
        )
    comparison_keys = (
        "cpu_opening_gt_midday",
        "cpu_closing_gt_opening",
        "throughput_opening_gt_midday",
        "throughput_closing_gt_opening",
    )
    consistency = {
        key: {
            "passing_days": sum(bool(day[key]) for day in daily_comparisons),
            "days_checked": len(daily_comparisons),
            "consistent_all_days": bool(daily_comparisons)
            and all(bool(day[key]) for day in daily_comparisons),
        }
        for key in comparison_keys
    }
    session_statistics = {
        category: _metric_summary(values) for category, values in grouped.items()
    }
    all_consistent = all(
        result["consistent_all_days"] for result in consistency.values()
    )
    reproducibility_match = digest == expected_digest
    start_timestamp = min(timestamps).isoformat() if timestamps else None
    end_timestamp = max(timestamps).isoformat() if timestamps else None
    invalid_metric_count = sum(invalid_metrics.values())
    report = {
        "validation_passed": (
            expected_count_match
            and timestamps_contiguous
            and sum(missing_values.values()) == 0
            and sum(missing_context_values.values()) == 0
            and duplicate_timestamp_count == 0
            and invalid_metric_count == 0
            and invalid_source_label_count == 0
            and classification_mismatch_count == 0
            and invalid_context_count == 0
            and injection_marker_count == 0
            and boundary_checks_passed == boundary_checks_total
            and transition_count == expected_transition_count
            and all_consistent
            and reproducibility_match
        ),
        "sample_count": sample_count,
        "expected_sample_count": expected_sample_count,
        "timestamp_range_utc": {"start": start_timestamp, "end": end_timestamp},
        "weekday_weekend_counts": weekday_weekend_counts,
        "session_phase_counts": category_counts,
        "missing_values_by_column": missing_values,
        "missing_context_values": missing_context_values,
        "duplicate_timestamp_count": duplicate_timestamp_count,
        "invalid_metric_counts": invalid_metrics,
        "invalid_source_label_count": invalid_source_label_count,
        "classification_mismatch_count": classification_mismatch_count,
        "invalid_context_count": invalid_context_count,
        "timestamps_contiguous_at_configured_interval": timestamps_contiguous,
        "session_statistics": session_statistics,
        "daily_distribution_consistency": consistency,
        "boundary_validation": {
            "sampling_interval_seconds": settings.sample_interval_seconds,
            "all_boundaries_are_sampled_exactly": (
                boundary_checks_passed == boundary_checks_total
            ),
            "checks_passed": boundary_checks_passed,
            "checks_total": boundary_checks_total,
            "actual_phase_transitions": transition_count,
            "expected_phase_transitions": expected_transition_count,
        },
        "clean_sample_validation": {
            "source_label_values": sorted(source_label_values),
            "injected_or_injection_marker_count": injection_marker_count,
            "has_anomaly_ground_truth_labels": False,
        },
        "reproducibility": {
            "same_seed_and_configuration_match": reproducibility_match,
            "sha256": digest,
            "regenerated_sha256": expected_digest,
        },
    }
    return report


def generate_reference_dataset(
    output_dir: str | Path = DEFAULT_OUTPUT,
    settings: ReferenceDatasetSettings = ReferenceDatasetSettings(),
) -> dict[str, Any]:
    """Create the CSV and manifest without ever replacing an existing path."""
    _validate_settings(settings)
    destination = Path(output_dir)
    csv_bytes = _serialize_samples(settings)
    destination.mkdir(parents=True, exist_ok=False)
    csv_path = destination / CSV_FILENAME
    csv_path.write_bytes(csv_bytes)
    validation = validate_dataset(destination, settings)
    manifest = {
        "dataset_version": settings.dataset_version,
        "description": (
            "Synthetic normal infrastructure telemetry generated by the "
            "Phase 3.4A session-aware generator; not actual NSE telemetry."
        ),
        "generation_settings": settings.as_manifest(),
        "csv_file": CSV_FILENAME,
        "csv_sha256": hashlib.sha256(csv_bytes).hexdigest(),
        "validation": validation,
        "modeling_assumptions": (
            "Metric curves and variability are generator assumptions, including "
            "the configured midday normal-burst probability; they are not "
            "measured exchange behavior."
        ),
    }
    (destination / MANIFEST_FILENAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "dataset_dir": str(destination),
        "csv_path": str(csv_path),
        "manifest_path": str(destination / MANIFEST_FILENAME),
        "validation": validation,
    }


def validate_from_manifest(dataset_dir: str | Path) -> dict[str, Any]:
    destination = Path(dataset_dir)
    manifest = json.loads(
        (destination / MANIFEST_FILENAME).read_text(encoding="utf-8")
    )
    settings_data = manifest["generation_settings"]
    configured_version = settings_data.get("dataset_version", DATASET_VERSION)
    if manifest.get("dataset_version") != configured_version:
        raise ValueError(f"Unsupported dataset version in {destination}.")
    settings = ReferenceDatasetSettings(
        seed=int(settings_data["seed"]),
        start_date_local=date.fromisoformat(settings_data["start_date_local"]),
        days=int(settings_data["days"]),
        sample_interval_seconds=int(settings_data["sample_interval_seconds"]),
        dataset_version=str(configured_version),
    )
    return validate_dataset(destination, settings)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate or validate an isolated versioned reference dataset."
    )
    parser.add_argument(
        "command",
        choices=("generate", "validate"),
        nargs="?",
        default="generate",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--version", default=DATASET_VERSION)
    parser.add_argument(
        "--start-date",
        type=date.fromisoformat,
        default=DEFAULT_START_DATE,
        help="Local Monday starting the generated dataset (YYYY-MM-DD).",
    )
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument(
        "--interval-seconds", type=int, default=DEFAULT_INTERVAL_SECONDS
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "generate":
            result = generate_reference_dataset(
                args.output,
                ReferenceDatasetSettings(
                    seed=args.seed,
                    start_date_local=args.start_date,
                    days=args.days,
                    sample_interval_seconds=args.interval_seconds,
                    dataset_version=args.version,
                ),
            )
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["validation"]["validation_passed"] else 1
        report = validate_from_manifest(args.output)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["validation_passed"] else 1
    except (OSError, ValueError, KeyError) as error:
        print(f"reference dataset error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
