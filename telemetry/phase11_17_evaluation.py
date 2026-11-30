"""Larger isolated bucket-level evaluation layered on the Phase 11.16 scorer."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
import csv
import json
import os
from pathlib import Path
import random
import sqlite3
import statistics
import argparse
from zoneinfo import ZoneInfo

from telemetry.bucket_analysis import (
    aggregate_15m_bucket,
    persist_bucket_summary,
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
from telemetry.phase11_16_evaluation import _metrics
from telemetry.storage import initialize_simulation_database

INDIA = ZoneInfo("Asia/Kolkata")
SEED = 111017
PHASES = ("opening", "active_trading", "closing")
PHASE_SLOTS = {
    "opening": (time(9, 15), time(9, 30), time(9, 45)),
    "active_trading": tuple(
        (datetime.combine(date(2000, 1, 1), time(10, 0)) + timedelta(minutes=15 * n)).time()
        for n in range(18)
    ),
    "closing": tuple(
        (datetime.combine(date(2000, 1, 1), time(14, 30)) + timedelta(minutes=15 * n)).time()
        for n in range(4)
    ),
}
SEVERITY_SCALE = {"LOW": 1.5, "MEDIUM": 3.5, "HIGH": 8.0}
DURATION_SECONDS = {"LOW": 15, "MEDIUM": 60, "HIGH": 180}


def _session_for(local_start: datetime) -> str:
    minute = local_start.hour * 60 + local_start.minute
    if minute < 10 * 60:
        return "opening"
    if minute < 14 * 60 + 30:
        return "active_trading"
    return "closing"


def _trading_dates(count: int) -> list[date]:
    result: list[date] = []
    current = date(2026, 11, 6)
    while len(result) < count:
        if current.weekday() < 5:
            result.append(current)
        current += timedelta(days=1)
    return result


def _baseline_for_slot(
    connection: sqlite3.Connection, phase: str, slot: str
) -> dict[str, tuple[float, float]]:
    rows = connection.execute(
        """
        SELECT bucket_start_utc, bucket_end_utc
        FROM telemetry_buckets_15m
        WHERE data_origin='historical_synthetic'
          AND session_phase=? AND slot_start_local=?
          AND is_complete=1 AND is_contaminated=0 AND is_trading_day=1
          AND confirmed_anomalous=0 AND structural_invalid_count=0
          AND duplicate_second_count=0 AND injected_sample_count=0
          AND unique_second_count=900 AND coverage_pct=100
        ORDER BY trading_date DESC, bucket_start_utc DESC LIMIT 7
        """,
        (phase, slot),
    ).fetchall()
    if len(rows) < 7:
        raise RuntimeError(f"Only {len(rows)} clean baseline buckets for {phase}/{slot}.")
    values: dict[str, list[float]] = {metric: [] for metric in METRICS}
    for row in rows:
        samples = connection.execute(
            """
            SELECT cpu_utilization_pct, ram_utilization_pct,
                   transaction_throughput_tps
            FROM telemetry_samples
            WHERE timestamp_utc >= ? AND timestamp_utc < ?
            ORDER BY timestamp_utc
            """,
            (row[0], row[1]),
        ).fetchall()
        if len(samples) != 900:
            raise RuntimeError(f"Incomplete clean baseline bucket {row[0]}.")
        for metric, index in zip(METRICS, range(3), strict=True):
            values[metric].append(statistics.median(float(sample[index]) for sample in samples))
    result: dict[str, tuple[float, float]] = {}
    for metric, bucket_medians in values.items():
        center = statistics.median(bucket_medians)
        mad = statistics.median(abs(value - center) for value in bucket_medians)
        result[metric] = (center, mad)
    return result


def _metric_counts(
    rows: list[dict[str, object]], prediction_key: str, actual_key: str
) -> dict[str, object]:
    tp = fp = tn = fn = 0
    for row in rows:
        actual = row[actual_key] == "ANOMALY"
        predicted = row[prediction_key] in ("HIGH_ANOMALY", "LOW_ANOMALY")
        if actual and predicted:
            tp += 1
        elif actual:
            fn += 1
        elif predicted:
            fp += 1
        else:
            tn += 1
    result = _metrics(tp, fp, tn, fn)
    result["false_positive_rate"] = fp / (fp + tn) if fp + tn else 0.0
    return result


def run_evaluation(
    database_path: str | Path,
    baseline_path: str | Path,
    report_path: str | Path,
    csv_path: str | Path,
    *,
    requested_per_session_class: int = 50,
) -> dict[str, object]:
    database = Path(database_path).expanduser().resolve()
    baseline_path = Path(baseline_path).expanduser().resolve()
    report_path = Path(report_path).expanduser().resolve()
    csv_path = Path(csv_path).expanduser().resolve()
    if database.exists():
        raise FileExistsError(f"Refusing to overwrite evaluation DB: {database}")
    if not baseline_path.is_file():
        raise FileNotFoundError(f"Clean historical baseline is missing: {baseline_path}")
    if requested_per_session_class < 1:
        raise ValueError("requested_per_session_class must be positive.")
    initialize_simulation_database(database, 60)
    sessions = parse_market_sessions("09:15-15:30")
    rng = random.Random(SEED)
    per_phase: dict[str, list[tuple[date, time, str]]] = {
        phase: [] for phase in PHASES
    }
    for trading_day in _trading_dates(40):
        record_market_calendar_day(
            database, trading_day, is_trading_day=True,
            source="Phase 11.17 synthetic evaluation calendar",
        )
        for phase in PHASES:
            for slot in PHASE_SLOTS[phase]:
                per_phase[phase].append((trading_day, slot, phase))
    selected: list[tuple[date, time, str, bool]] = []
    for phase in PHASES:
        need = requested_per_session_class * 2
        available = per_phase[phase][:need]
        if len(available) < need:
            raise RuntimeError(f"Not enough candidate buckets for session {phase}.")
        for index, (day, slot, session) in enumerate(available):
            selected.append((day, slot, session, bool(index % 2)))
    selected.sort(key=lambda item: (item[0], item[1]))
    if len(selected) != requested_per_session_class * 2 * len(PHASES):
        raise RuntimeError("Unexpected selected bucket count.")

    baseline_cache: dict[tuple[str, str], dict[str, tuple[float, float]]] = {}
    with sqlite3.connect(baseline_path, timeout=30) as baseline_db:
        for _, slot_time, phase, _ in selected:
            slot = slot_time.strftime("%H:%M")
            if (phase, slot) not in baseline_cache:
                baseline_cache[(phase, slot)] = _baseline_for_slot(
                    baseline_db, phase, slot
                )

    truth_rows: list[tuple[object, ...]] = []
    bucket_ids: list[tuple[str, str, str, str, int, str, int, str, str | None, str | None, str | None]] = []
    csv_temp = csv_path.with_suffix(".partial.csv")
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database, timeout=30) as connection:
        connection.execute(
            """
            CREATE TABLE phase11_17_ground_truth (
                bucket_start_utc TEXT NOT NULL,
                metric TEXT NOT NULL,
                is_anomaly INTEGER NOT NULL,
                severity TEXT,
                injection_start_utc TEXT,
                injection_end_utc TEXT,
                injection_duration_seconds INTEGER NOT NULL,
                PRIMARY KEY(bucket_start_utc, metric)
            )
            """
        )
    for index, (day, slot_time, phase, anomalous_bucket) in enumerate(selected):
        local_start = datetime.combine(day, slot_time, tzinfo=INDIA)
        start = local_start.astimezone(timezone.utc)
        end = start + timedelta(minutes=15)
        slot = slot_time.strftime("%H:%M")
        baselines = baseline_cache[(phase, slot)]
        severity: str | None = None
        injected_metric: str | None = None
        direction: str | None = None
        duration = 0
        injection_start: datetime | None = None
        injection_end: datetime | None = None
        if anomalous_bucket:
            severity = ("LOW", "MEDIUM", "HIGH")[(index // 2) % 3]
            injected_metric = METRICS[(index // 6) % len(METRICS)]
            direction = "HIGH" if (index // 3) % 2 == 0 else "LOW"
            duration = DURATION_SECONDS[severity]
            offset = (150 + (index * 37) % 500)
            injection_start = start + timedelta(seconds=offset)
            injection_end = injection_start + timedelta(seconds=duration)
        rows = []
        current = start
        expected = 0
        for sample_index in range(900):
            sample = generate_sample(current, sessions, rng=rng)
            context = {
                **sample.workload_context,
                "data_origin": "accelerated_simulation",
                "simulation_speed": 60,
                "simulation_clock": True,
                "phase11_17_synthetic": True,
                "anomaly_injected": False,
            }
            cpu = sample.cpu_utilization_pct
            ram = sample.ram_utilization_pct
            tps = sample.transaction_throughput_tps
            active_injection = anomalous_bucket and (
                injection_start is not None
                and injection_start <= current < injection_end
            )
            if active_injection and injected_metric:
                context["anomaly_injected"] = True
                context["phase11_17_injected_metric"] = injected_metric
                context["phase11_17_severity"] = severity
                center, mad = baselines[injected_metric]
                effect = max(mad * SEVERITY_SCALE[severity], center * {
                    "LOW": 0.01, "MEDIUM": 0.03, "HIGH": 0.08
                }[severity], 1.0 if injected_metric == "tps" else 0.5)
                value = center + effect if direction == "HIGH" else max(0.0, center - effect)
                if injected_metric == "cpu":
                    cpu = min(100.0, value)
                elif injected_metric == "ram":
                    ram = min(100.0, value)
                else:
                    tps = max(0, int(round(value)))
            rows.append(
                (
                    current.isoformat(), sample.source_label, cpu, ram, tps,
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
        summary = aggregate_15m_bucket(database, start, as_of_utc=end)
        if not summary.is_complete or summary.sample_count != 900:
            raise RuntimeError(f"Incomplete evaluation bucket {start.isoformat()}.")
        persist_bucket_summary(database, summary)
        for metric in METRICS:
            is_positive = bool(anomalous_bucket and injected_metric == metric)
            truth_rows.append((
                start.isoformat(), metric, int(is_positive),
                severity if is_positive else None,
                injection_start.isoformat() if is_positive and injection_start else None,
                injection_end.isoformat() if is_positive and injection_end else None,
                duration if is_positive else 0,
            ))
        bucket_ids.append((
            start.isoformat(), end.isoformat(), phase, slot, 900,
            injected_metric or "", int(anomalous_bucket), severity or "",
            injection_start.isoformat() if injection_start else None,
            injection_end.isoformat() if injection_end else None,
            direction,
        ))
        if index % 20 == 19:
            print(f"Generated {index + 1}/{len(selected)} complete buckets.", flush=True)
    with sqlite3.connect(database, timeout=60) as connection:
        connection.executemany(
            "INSERT INTO phase11_17_ground_truth VALUES (?, ?, ?, ?, ?, ?, ?)",
            truth_rows,
        )
    os.environ[BASELINE_DATABASE_ENV] = str(baseline_path)
    processed = process_shadow_completed_buckets(database)
    expected_decisions = len(truth_rows)
    if processed != expected_decisions:
        raise RuntimeError(f"Scored {processed}/{expected_decisions} decisions.")

    labels = {
        (row[0], row[1]): row[2:]
        for row in truth_rows
    }
    with sqlite3.connect(database, timeout=30) as telemetry_db, sqlite3.connect(
        shadow_database_path(database), timeout=30
    ) as result_db:
        telemetry_db.row_factory = sqlite3.Row
        result_db.row_factory = sqlite3.Row
        sidecar_rows = result_db.execute(
            """
            SELECT bucket_start_utc, metric, experimental_status, score,
                   threshold, readiness_state, baseline_bucket_count,
                   baseline_median, target_median, isolation_forest_status,
                   isolation_forest_score, model_agreement
            FROM shadow_decisions WHERE data_origin='accelerated_simulation'
            ORDER BY bucket_start_utc, metric
            """
        ).fetchall()
        integrity = telemetry_db.execute("PRAGMA quick_check").fetchone()[0]
        actuals_by_bucket = {}
        for bucket, end, *_ in bucket_ids:
            row = telemetry_db.execute(
                """
                SELECT COUNT(*) AS sample_count,
                       AVG(cpu_utilization_pct) AS cpu_average,
                       AVG(ram_utilization_pct) AS ram_average,
                       AVG(transaction_throughput_tps) AS tps_average
                FROM telemetry_samples
                WHERE timestamp_utc >= ? AND timestamp_utc < ?
                """,
                (bucket, end),
            ).fetchone()
            if row["sample_count"] != 900:
                raise RuntimeError(f"CSV detail missing raw samples for {bucket}.")
            actuals_by_bucket[bucket] = row
    sidecar_by_bucket: dict[str, dict[str, sqlite3.Row]] = defaultdict(dict)
    for row in sidecar_rows:
        sidecar_by_bucket[row["bucket_start_utc"]][row["metric"]] = row
    results: list[dict[str, object]] = []
    csv_fields = [
        "bucket_start_utc", "bucket_end_utc", "session", "sample_count",
        "cpu_actual_average", "cpu_expected_baseline",
        "cpu_ground_truth", "cpu_injection",
        "cpu_phase11_10_score", "cpu_phase11_10_threshold", "cpu_phase11_10_readiness",
        "cpu_phase11_10_result", "cpu_isolation_forest_score", "cpu_isolation_forest_result", "cpu_model_agreement",
        "ram_actual_average", "ram_expected_baseline",
        "ram_ground_truth", "ram_injection",
        "ram_phase11_10_score", "ram_phase11_10_threshold", "ram_phase11_10_readiness",
        "ram_phase11_10_result", "ram_isolation_forest_score", "ram_isolation_forest_result", "ram_model_agreement",
        "tps_actual_average", "tps_expected_baseline",
        "tps_ground_truth", "tps_injection",
        "tps_phase11_10_score", "tps_phase11_10_threshold", "tps_phase11_10_readiness",
        "tps_phase11_10_result", "tps_isolation_forest_score", "tps_isolation_forest_result", "tps_model_agreement",
    ]
    with csv_temp.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=csv_fields)
        writer.writeheader()
        for bucket, end, phase, slot, _, injected_metric, _, severity, _, _, direction in bucket_ids:
            actuals = actuals_by_bucket[bucket]
            output: dict[str, object] = {
                "bucket_start_utc": bucket,
                "bucket_end_utc": end,
                "session": phase,
                "sample_count": actuals["sample_count"],
            }
            for metric, source_col, actual_col in (
                ("cpu", "cpu_average", "cpu_actual_average"),
                ("ram", "ram_average", "ram_actual_average"),
                ("tps", "tps_average", "tps_actual_average"),
            ):
                actual = actuals[source_col]
                result_row = sidecar_by_bucket[bucket][metric]
                is_positive, label_severity, label_start, label_end, label_duration = labels[(bucket, metric)]
                detail = (
                    f"{injected_metric}:{direction}:{severity}:{label_duration}s:"
                    f"{label_start}..{label_end}"
                    if is_positive else ""
                )
                output[actual_col] = actual
                output[f"{metric}_expected_baseline"] = result_row["baseline_median"]
                output[f"{metric}_ground_truth"] = "ANOMALY" if is_positive else "NORMAL"
                output[f"{metric}_injection"] = detail
                output[f"{metric}_phase11_10_score"] = result_row["score"]
                output[f"{metric}_phase11_10_threshold"] = result_row["threshold"]
                output[f"{metric}_phase11_10_readiness"] = result_row["readiness_state"]
                output[f"{metric}_phase11_10_result"] = result_row["experimental_status"]
                output[f"{metric}_isolation_forest_score"] = result_row["isolation_forest_score"]
                output[f"{metric}_isolation_forest_result"] = result_row["isolation_forest_status"]
                output[f"{metric}_model_agreement"] = result_row["model_agreement"]
                results.append({
                    "bucket_start_utc": bucket,
                    "session": phase,
                    "metric": metric,
                    "ground_truth": output[f"{metric}_ground_truth"],
                    "phase11_10": result_row["experimental_status"],
                    "isolation_forest": result_row["isolation_forest_status"],
                    "severity": label_severity,
                })
            writer.writerow(output)
    csv_temp.replace(csv_path)

    all_results = results
    model_summaries: dict[str, object] = {}
    for model_key, prediction_key in (
        ("phase_11_10_adaptive_detector", "phase11_10"),
        ("isolation_forest", "isolation_forest"),
    ):
        model_summaries[model_key] = _metric_counts(
            all_results, prediction_key, "ground_truth"
        )
    by_session: dict[str, object] = {}
    for phase in PHASES:
        phase_rows = [row for row in all_results if row["session"] == phase]
        by_session[phase] = {
            model_key: _metric_counts(phase_rows, pred, "ground_truth")
            for model_key, pred in (
                ("phase_11_10_adaptive_detector", "phase11_10"),
                ("isolation_forest", "isolation_forest"),
            )
        }
    by_severity: dict[str, object] = {}
    for severity in ("LOW", "MEDIUM", "HIGH"):
        severity_rows = [
            row for row in all_results
            if row["ground_truth"] == "ANOMALY" and row["severity"] == severity
        ]
        # Include every normal decision as a negative control for FPR.
        severity_rows += [
            row for row in all_results if row["ground_truth"] == "NORMAL"
        ]
        by_severity[severity] = {
            model_key: _metric_counts(severity_rows, pred, "ground_truth")
            for model_key, pred in (
                ("phase_11_10_adaptive_detector", "phase11_10"),
                ("isolation_forest", "isolation_forest"),
            )
        }
    report: dict[str, object] = {
        "phase": "11.17",
        "status": "COMPLETE" if len(bucket_ids) == requested_per_session_class * 2 * 3 else "PARTIAL",
        "dataset_type": "SYNTHETIC DATA · SIMULATED MARKET CLOCK · EXPERIMENTAL / DEMO ONLY",
        "seed": SEED,
        "evaluation_unit": "15-minute bucket × metric",
        "requested_buckets": requested_per_session_class * 2 * 3,
        "actual_buckets": len(bucket_ids),
        "actual_samples": len(bucket_ids) * 900,
        "buckets_per_session": {phase: sum(item[2] == phase for item in bucket_ids) for phase in PHASES},
        "normal_buckets_per_session": {phase: requested_per_session_class for phase in PHASES},
        "anomalous_buckets_per_session": {phase: requested_per_session_class for phase in PHASES},
        "total_decisions": len(all_results),
        "ground_truth_anomalous_metric_decisions": sum(row["ground_truth"] == "ANOMALY" for row in all_results),
        "ground_truth_normal_metric_decisions": sum(row["ground_truth"] == "NORMAL" for row in all_results),
        "severity_counts": {
            severity: sum(
                row["ground_truth"] == "ANOMALY" and row["severity"] == severity
                for row in all_results
            )
            for severity in ("LOW", "MEDIUM", "HIGH")
        },
        "severity_duration_seconds": DURATION_SECONDS,
        "training_test_leakage": False,
        "isolation_forest_training_source": (
            "Seven clean matched buckets from separate Phase 11.15 historical "
            "synthetic database; evaluation DB is never used for training."
        ),
        "database": str(database),
        "baseline_database": str(baseline_path),
        "detailed_csv": str(csv_path),
        "database_integrity": integrity,
        "models": model_summaries,
        "session_wise": by_session,
        "severity_wise": by_severity,
        "injection_labels": "Only the injected metric is ground-truth anomalous; other metrics in that bucket remain normal.",
        "one_minute_detection_claim": (
            "No sub-window detection claim. Decisions are generated after complete "
            "15-minute buckets; 15/60/180-second incidents retain bucket-level labels."
        ),
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run isolated Phase 11.17 bucket-level model evaluation."
    )
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--baseline-database", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--per-session-class", type=int, default=50)
    args = parser.parse_args()
    result = run_evaluation(
        args.database,
        args.baseline_database,
        args.report,
        args.csv,
        requested_per_session_class=args.per_session_class,
    )
    print(json.dumps({
        "status": result["status"],
        "actual_buckets": result["actual_buckets"],
        "actual_samples": result["actual_samples"],
        "models": result["models"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
