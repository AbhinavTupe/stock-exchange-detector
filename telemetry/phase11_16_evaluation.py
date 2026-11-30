"""Reproducible demo-only bucket comparison for Phase 11.16."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import random
import sqlite3
from zoneinfo import ZoneInfo

from telemetry.bucket_analysis import (
    aggregate_15m_bucket,
    persist_bucket_summary,
    process_completed_bucket_windows,
    record_market_calendar_day,
)
from telemetry.config import parse_market_sessions
from telemetry.experimental_shadow import (
    BASELINE_DATABASE_ENV,
    METRICS,
    process_shadow_completed_buckets,
    shadow_database_path,
)
from telemetry.generator import generate_sample
from telemetry.storage import initialize_simulation_database

INDIA = ZoneInfo("Asia/Kolkata")
SEED = 111016
INJECTION_SECONDS = 15
INJECTION_OFFSET_SECONDS = 420


def _metrics(tp: int, fp: int, tn: int, fn: int) -> dict[str, object]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {
        "true_positives": tp,
        "false_positives": fp,
        "true_negatives": tn,
        "false_negatives": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "confusion_matrix": {
            "labels": ["ANOMALY", "NORMAL"],
            "rows_actual_anomaly_normal": [[tp, fn], [fp, tn]],
        },
    }


def run_evaluation(
    database_path: str | Path,
    baseline_path: str | Path,
    output_path: str | Path,
    *,
    trading_day: date = date(2026, 11, 6),
) -> dict[str, object]:
    """Create six labelled session buckets and compare both persisted decisions."""
    database = Path(database_path).expanduser().resolve()
    baseline = Path(baseline_path).expanduser().resolve()
    output = Path(output_path).expanduser().resolve()
    if database.exists():
        raise FileExistsError(f"Refusing to overwrite evaluation DB: {database}")
    if not baseline.is_file():
        raise FileNotFoundError(f"Clean historical baseline is missing: {baseline}")
    if trading_day.weekday() >= 5:
        raise ValueError("Evaluation trading day must be a weekday.")

    initialize_simulation_database(database, 60)
    record_market_calendar_day(
        database,
        trading_day,
        is_trading_day=True,
        source="Phase 11.16 deterministic demo evaluation",
    )
    sessions = parse_market_sessions("09:15-15:30")
    rng = random.Random(SEED)
    slots = (
        time(9, 15),
        time(9, 30),
        time(10, 0),
        time(10, 15),
        time(14, 30),
        time(14, 45),
    )
    labels: list[tuple[str, str, int, str | None, str | None, str | None]] = []
    bucket_starts: list[datetime] = []
    with sqlite3.connect(database, timeout=30) as connection:
        connection.execute(
            """
            CREATE TABLE phase11_16_ground_truth (
                bucket_start_utc TEXT NOT NULL,
                metric TEXT NOT NULL,
                is_anomaly INTEGER NOT NULL CHECK (is_anomaly IN (0, 1)),
                injection_start_utc TEXT,
                injection_end_utc TEXT,
                severity TEXT,
                PRIMARY KEY (bucket_start_utc, metric)
            )
            """
        )
    for slot_index, start_time in enumerate(slots):
        local_start = datetime.combine(trading_day, start_time, tzinfo=INDIA)
        start_utc = local_start.astimezone(timezone.utc)
        end_utc = start_utc + timedelta(minutes=15)
        injected = slot_index % 2 == 1
        injection_start = start_utc + timedelta(seconds=INJECTION_OFFSET_SECONDS)
        injection_end = injection_start + timedelta(seconds=INJECTION_SECONDS)
        rows = []
        current = start_utc
        for sample_index in range(900):
            sample = generate_sample(current, sessions, rng=rng)
            is_injected_sample = injected and (
                INJECTION_OFFSET_SECONDS
                <= sample_index
                < INJECTION_OFFSET_SECONDS + INJECTION_SECONDS
            )
            context = {
                **sample.workload_context,
                "data_origin": "accelerated_simulation",
                "simulation_speed": 60,
                "simulation_clock": True,
                "phase11_16_synthetic": True,
                "anomaly_injected": is_injected_sample,
            }
            rows.append(
                (
                    current.isoformat(),
                    sample.source_label,
                    100.0 if is_injected_sample else sample.cpu_utilization_pct,
                    100.0 if is_injected_sample else sample.ram_utilization_pct,
                    10000 if is_injected_sample else sample.transaction_throughput_tps,
                    json.dumps(context, sort_keys=True),
                )
            )
            current += timedelta(seconds=1)
        with sqlite3.connect(database, timeout=30) as connection:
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
        summary = aggregate_15m_bucket(
            database, start_utc, as_of_utc=end_utc
        )
        if not summary.is_complete or summary.sample_count != 900:
            raise RuntimeError(
                f"Expected an exact 900-sample bucket at {start_utc.isoformat()}."
            )
        persist_bucket_summary(database, summary)
        bucket_starts.append(start_utc)
        labels.extend(
            (
                start_utc.isoformat(),
                metric,
                int(injected),
                injection_start.isoformat() if injected else None,
                injection_end.isoformat() if injected else None,
                "HIGH" if injected else None,
            )
            for metric in METRICS
        )
    with sqlite3.connect(database, timeout=30) as connection:
        connection.executemany(
            """
            INSERT INTO phase11_16_ground_truth (
                bucket_start_utc, metric, is_anomaly, injection_start_utc,
                injection_end_utc, severity
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            labels,
        )
    process_completed_bucket_windows(
        database,
        now=bucket_starts[-1] + timedelta(minutes=15, seconds=1),
    )
    os.environ[BASELINE_DATABASE_ENV] = str(baseline)
    scored = process_shadow_completed_buckets(database)
    if scored != len(labels):
        raise RuntimeError(f"Expected {len(labels)} model decisions; scored {scored}.")

    sidecar_path = shadow_database_path(database)
    with sqlite3.connect(database) as truth_db, sqlite3.connect(sidecar_path) as model_db:
        truth = {
            (bucket, metric): {
                "is_anomaly": bool(is_anomaly),
                "injection_start_utc": injection_start,
                "injection_end_utc": injection_end,
                "severity": severity,
            }
            for bucket, metric, is_anomaly, injection_start, injection_end, severity
            in truth_db.execute(
                "SELECT bucket_start_utc, metric, is_anomaly, "
                "injection_start_utc, injection_end_utc, severity "
                "FROM phase11_16_ground_truth"
            )
        }
        decisions = model_db.execute(
            """
            SELECT bucket_start_utc, metric, experimental_status,
                   isolation_forest_status
            FROM shadow_decisions
            WHERE data_origin = 'accelerated_simulation'
            """
        ).fetchall()
        integrity = truth_db.execute("PRAGMA quick_check").fetchone()[0]
    if len(decisions) != len(truth):
        raise RuntimeError("Model outputs and labelled bucket/metric pairs differ.")
    counts = {
        "phase_11_10_adaptive_detector": [0, 0, 0, 0],
        "isolation_forest": [0, 0, 0, 0],
    }
    per_bucket = []
    anomalies = {"HIGH_ANOMALY", "LOW_ANOMALY"}
    for bucket, metric, phase_status, forest_status in decisions:
        label = truth[(bucket, metric)]
        actual = label["is_anomaly"]
        phase_predicted = phase_status in anomalies
        forest_predicted = forest_status in anomalies
        for name, predicted in (
            ("phase_11_10_adaptive_detector", phase_predicted),
            ("isolation_forest", forest_predicted),
        ):
            index = 0 if actual and predicted else 1 if predicted else 3 if actual else 2
            counts[name][index] += 1
        per_bucket.append(
            {
                "bucket_start_utc": bucket,
                "metric": metric,
                "ground_truth": "ANOMALY" if actual else "NORMAL",
                "injection_start_utc": label["injection_start_utc"],
                "injection_end_utc": label["injection_end_utc"],
                "severity": label["severity"],
                "phase_11_10": phase_status,
                "isolation_forest": forest_status,
            }
        )
    result: dict[str, object] = {
        "phase": "11.16",
        "dataset_type": "SYNTHETIC DATA · SIMULATED MARKET CLOCK · DEMO ONLY",
        "evaluation_unit": "15-minute bucket × metric (bucket-level decisions)",
        "seed": SEED,
        "trading_date": trading_day.isoformat(),
        "baseline_database": str(baseline),
        "evaluation_database": str(database),
        "test_bucket_count": len(bucket_starts),
        "sample_count": len(bucket_starts) * 900,
        "sessions": {"opening": 2, "active_trading": 2, "closing": 2},
        "normal_buckets": 3,
        "anomalous_buckets": 3,
        "injection": {
            "metrics": list(METRICS),
            "severity": "HIGH",
            "seconds_per_anomalous_bucket": INJECTION_SECONDS,
            "offset_seconds": INJECTION_OFFSET_SECONDS,
            "ground_truth_labels_persisted": True,
        },
        "training_test_leakage": False,
        "isolation_forest_training_source": (
            "Seven clean matched historical buckets from the separate Phase 11.15 "
            "baseline; none of the six evaluation buckets."
        ),
        "models": {
            name: _metrics(*values)
            for name, values in counts.items()
        },
        "decisions": sorted(per_bucket, key=lambda row: (
            row["bucket_start_utc"], row["metric"]
        )),
        "sqlite_integrity": integrity,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build a labelled demo-only Phase 11.16 bucket evaluation."
    )
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--baseline-database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run_evaluation(
        args.database, args.baseline_database, args.output
    )
    print(json.dumps({
        "samples": result["sample_count"],
        "test_buckets": result["test_bucket_count"],
        "models": result["models"],
        "integrity": result["sqlite_integrity"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
