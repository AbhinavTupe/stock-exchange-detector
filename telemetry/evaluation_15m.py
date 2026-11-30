"""Reproducible, controlled evaluation for the 15-minute analysis layer."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sqlite3
import statistics
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from telemetry.anomaly_15m import analyze_15m_window
from telemetry.config import parse_market_sessions
from telemetry.generator import generate_sample
from telemetry.storage import initialize_database

INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
MARKET_SESSIONS = parse_market_sessions("09:15-15:30")
EVALUATION_SEED = 15012026


@dataclass(frozen=True)
class Scenario:
    name: str
    target_end_local: datetime
    label_anomalous: bool
    kind: str = "normal"
    onset_seconds: int | None = None


SCENARIOS = (
    Scenario("normal_opening", datetime(2026, 10, 26, 10, 0, tzinfo=INDIA_TIMEZONE), False),
    Scenario("normal_midday", datetime(2026, 10, 26, 10, 45, tzinfo=INDIA_TIMEZONE), False),
    Scenario("normal_closing", datetime(2026, 10, 26, 15, 15, tzinfo=INDIA_TIMEZONE), False),
    Scenario("normal_off_session", datetime(2026, 10, 26, 8, 15, tzinfo=INDIA_TIMEZONE), False),
    Scenario("normal_weekend", datetime(2026, 10, 31, 12, 45, tzinfo=INDIA_TIMEZONE), False),
    Scenario(
        "reference_contaminated",
        datetime(2026, 10, 26, 10, 0, tzinfo=INDIA_TIMEZONE),
        False,
        "contaminated_reference",
    ),
    Scenario(
        "sudden_cpu_spike",
        datetime(2026, 10, 26, 10, 0, tzinfo=INDIA_TIMEZONE),
        True,
        "sudden",
        300,
    ),
    Scenario(
        "sustained_cpu_increase",
        datetime(2026, 10, 26, 10, 45, tzinfo=INDIA_TIMEZONE),
        True,
        "sustained",
        0,
    ),
    Scenario(
        "short_spike_hidden_by_average",
        datetime(2026, 10, 26, 10, 45, tzinfo=INDIA_TIMEZONE),
        True,
        "short",
        300,
    ),
    Scenario(
        "opening_to_midday_transition",
        datetime(2026, 10, 26, 10, 15, tzinfo=INDIA_TIMEZONE),
        False,
        "transition",
    ),
    Scenario(
        "incomplete_target",
        datetime(2026, 10, 26, 10, 45, tzinfo=INDIA_TIMEZONE),
        False,
        "incomplete_target",
    ),
    Scenario(
        "insufficient_reference",
        datetime(2026, 10, 26, 10, 45, tzinfo=INDIA_TIMEZONE),
        False,
        "insufficient_reference",
    ),
)


def _insert_scenario(database_path: Path, scenario: Scenario) -> tuple[Any, int]:
    target_end = scenario.target_end_local.astimezone(timezone.utc)
    target_start = target_end - timedelta(minutes=15)
    reference_start = target_end - timedelta(minutes=45)
    reference_count = 1200 if scenario.kind == "insufficient_reference" else 1800
    target_count = 900
    if scenario.kind == "incomplete_target":
        target_count = 700
    seed = EVALUATION_SEED + sum(ord(character) for character in scenario.name)
    rng = random.Random(seed)
    rows = []
    observations = []
    for index in range(reference_count):
        timestamp = reference_start + timedelta(seconds=index)
        sample = generate_sample(timestamp, MARKET_SESSIONS, rng=rng)
        context = dict(sample.workload_context)
        cpu = sample.cpu_utilization_pct
        injected_reference = (
            scenario.kind == "contaminated_reference" and index < 60
        )
        if injected_reference:
            cpu = 95.0
            context["anomaly_injected"] = True
        rows.append(
            (
                timestamp.isoformat(),
                sample.source_label,
                cpu,
                sample.ram_utilization_pct,
                sample.transaction_throughput_tps,
                json.dumps(context, sort_keys=True),
            )
        )
    for target_index in range(target_count):
        timestamp = target_start + timedelta(seconds=target_index)
        sample = generate_sample(timestamp, MARKET_SESSIONS, rng=rng)
        context = dict(sample.workload_context)
        cpu = sample.cpu_utilization_pct
        if scenario.kind == "sudden" and target_index == scenario.onset_seconds:
            cpu = 100.0
            observations.append((timestamp, cpu))
        elif scenario.kind == "sustained":
            cpu = min(100.0, cpu + 20)
            if target_index < 60:
                observations.append((timestamp, cpu))
        elif (
            scenario.kind == "short"
            and scenario.onset_seconds is not None
            and scenario.onset_seconds
            <= target_index
            < scenario.onset_seconds + 3
        ):
            cpu = min(100.0, cpu + 45)
            observations.append((timestamp, cpu))
        context["anomaly_injected"] = False
        rows.append(
            (
                timestamp.isoformat(),
                sample.source_label,
                cpu,
                sample.ram_utilization_pct,
                sample.transaction_throughput_tps,
                json.dumps(context, sort_keys=True),
            )
        )

    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.executemany(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        for timestamp, cpu in observations:
            connection.execute(
                """
                INSERT INTO anomaly_observations (
                    timestamp_utc, workload_context_key, actual_cpu_pct,
                    expected_cpu_pct, residual_pct, dynamic_threshold_pct,
                    anomaly_score, severity, explanation
                ) VALUES (?, 'weekday_market_session', ?, 50, ?, 10, 2, 'high',
                          'controlled evaluation detector evidence')
                """,
                (timestamp.isoformat(), cpu, cpu - 50),
            )

    result = analyze_15m_window(
        database_path,
        target_end,
        analysis_timestamp_utc=target_end,
    )
    return result, len(rows)


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


def run_controlled_evaluation() -> dict[str, Any]:
    """Evaluate labeled generated workloads and injected CPU incidents."""
    outputs = []
    with tempfile.TemporaryDirectory(prefix="ariviti-15m-evaluation-") as directory:
        for scenario in SCENARIOS:
            database_path = Path(directory) / f"{scenario.name}.db"
            initialize_database(database_path)
            result, telemetry_count = _insert_scenario(database_path, scenario)
            eligible = result.status in ("NORMAL", "ANOMALOUS")
            detection_delay = None
            if scenario.label_anomalous and result.status == "ANOMALOUS":
                incident_start = (
                    datetime.fromisoformat(result.target_start_utc)
                    + timedelta(seconds=scenario.onset_seconds or 0)
                )
                detection_delay = round(
                    (
                        datetime.fromisoformat(result.analysis_timestamp_utc)
                        - incident_start
                    ).total_seconds(),
                    3,
                )
            outputs.append(
                {
                    "scenario": scenario.name,
                    "label_anomalous": scenario.label_anomalous,
                    "status": result.status,
                    "eligible_for_classification_metrics": eligible,
                    "detection_delay_seconds": detection_delay,
                    "reference_contaminated": result.reference_contaminated,
                    "reference_excluded_count": result.reference_excluded_count,
                    "target_coverage_pct": result.target_coverage_pct,
                    "reference_coverage_pct": result.reference_coverage_pct,
                    "anomaly_count": result.anomaly_count,
                    "sustained_anomaly_duration_seconds": (
                        result.sustained_anomaly_duration_seconds
                    ),
                    "cpu_deviation_pct": result.cpu_deviation_pct,
                    "cpu_variability_ratio": result.cpu_variability_ratio,
                    "telemetry_rows": telemetry_count,
                    "explanation": result.explanation,
                }
            )

    eligible_outputs = [
        item
        for item in outputs
        if item["eligible_for_classification_metrics"]
    ]
    true_positive = sum(
        item["label_anomalous"] and item["status"] == "ANOMALOUS"
        for item in eligible_outputs
    )
    false_positive = sum(
        not item["label_anomalous"] and item["status"] == "ANOMALOUS"
        for item in eligible_outputs
    )
    false_negative = sum(
        item["label_anomalous"] and item["status"] == "NORMAL"
        for item in eligible_outputs
    )
    true_negative = sum(
        not item["label_anomalous"] and item["status"] == "NORMAL"
        for item in eligible_outputs
    )
    delays = [
        item["detection_delay_seconds"]
        for item in eligible_outputs
        if item["detection_delay_seconds"] is not None
    ]
    precision = _ratio(true_positive, true_positive + false_positive)
    recall = _ratio(true_positive, true_positive + false_negative)
    f1 = (
        round(2 * precision * recall / (precision + recall), 6)
        if precision is not None and recall is not None and precision + recall
        else 0.0
        if precision == 0 or recall == 0
        else None
    )
    return {
        "report": "Option B 30-minute reference / 15-minute target controlled evaluation",
        "version": 1,
        "data_scope": (
            "Synthetic NSE_SIM generator samples and explicitly labeled CPU "
            "perturbations; not measured exchange telemetry."
        ),
        "methodology": (
            "One 1 Hz sequence per scenario covers the preceding 30-minute "
            "reference and 15-minute target. The analysis is run only after "
            "the target end. Controlled per-second anomaly-observation rows are "
            "provided for the sudden/short incidents and the first minute of "
            "the sustained incident to test signal integration; detector "
            "performance itself is not re-evaluated by this report."
        ),
        "seed": EVALUATION_SEED,
        "window_seconds": {"target": 900, "reference": 1800},
        "classification_metrics": {
            "eligible_windows": len(eligible_outputs),
            "excluded_windows": len(outputs) - len(eligible_outputs),
            "true_positives": true_positive,
            "false_positives": false_positive,
            "true_negatives": true_negative,
            "false_negatives": false_negative,
            "precision": precision,
            "recall": recall,
            "f1_score": f1,
            "mean_detection_delay_seconds": (
                round(statistics.fmean(delays), 3) if delays else None
            ),
            "detection_delay_seconds": delays,
        },
        "scenarios": outputs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate the 15-minute layer on controlled labeled datasets."
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Optional JSON report path. Existing paths are never overwritten.",
    )
    args = parser.parse_args()
    report = run_controlled_evaluation()
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(encoded, end="")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with args.output.open("x", encoding="utf-8", newline="\n") as report_file:
            report_file.write(encoded)
    except FileExistsError:
        parser.error(f"Refusing to overwrite existing evaluation report: {args.output}")
    print(f"Wrote controlled 15-minute evaluation report to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
