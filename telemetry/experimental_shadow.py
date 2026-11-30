"""Read-only Phase 11.10 shadow scoring with results in a separate SQLite file."""

from __future__ import annotations

from contextlib import closing, ExitStack
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
import statistics
import threading
from typing import Any

import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from telemetry.experimental_15m_v1 import (
    WINDOW_SECONDS,
    build_metric_reference,
    combined_detection,
    score_bucket_evidence,
)

LOGGER = logging.getLogger(__name__)
METRICS = ("cpu", "ram", "tps")
FEATURE_ENV = "PHASE11_14_ENABLE_SHADOW_DEMO"
PHASE11_15_FEATURE_ENV = "PHASE11_15_ENABLE_DEMO"
BASELINE_DATABASE_ENV = "PHASE11_15_BASELINE_DATABASE"
PRIMARY_MODEL_LABEL = "PHASE 11.10 · PRIMARY DEMO DETECTOR"
COMPARISON_MODEL_LABEL = "ISOLATION FOREST · COMPARISON"
NOT_APPROVED_LABEL = "DEMO ONLY — NOT PRODUCTION APPROVED"
CONFIG_PATH = (
    Path(__file__).resolve().parent.parent
    / "reports"
    / "phase11_10_evaluation_selected_config.json"
)


def shadow_enabled() -> bool:
    return (
        os.environ.get(PHASE11_15_FEATURE_ENV, "").strip() == "1"
        or os.environ.get(FEATURE_ENV, "").strip() == "1"
    )


def shadow_database_path(database_path: str | Path) -> Path:
    path = Path(database_path)
    return path.with_name(f"{path.stem}.experimental-shadow.sqlite3")


def baseline_database_path() -> Path | None:
    configured = os.environ.get(BASELINE_DATABASE_ENV, "").strip()
    return Path(configured).expanduser().resolve() if configured else None


def _load_frozen_parameters() -> dict[tuple[str, str], tuple[float, int]]:
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"Unable to read frozen Phase 11.10 configuration at {CONFIG_PATH}."
        ) from error
    if config.get("candidate") != (
        "Combined experimental 15-minute within-bucket scan "
        "with calibrated persistence gate"
    ):
        raise ValueError("Selected Phase 11.10 candidate does not match the scorer.")
    if config.get("eligible_for_integration") is not False:
        raise ValueError(
            "The frozen candidate eligibility state changed; refusing shadow startup."
        )
    raw_parameters = config.get("parameters")
    if not isinstance(raw_parameters, dict):
        raise ValueError("Frozen Phase 11.10 parameters are unavailable.")
    expected = {(metric, phase) for metric in METRICS for phase in (
        "opening", "active_trading", "closing"
    )}
    parsed: dict[tuple[str, str], tuple[float, int]] = {}
    for key, raw in raw_parameters.items():
        if not isinstance(key, str) or ":" not in key or not isinstance(raw, dict):
            raise ValueError("Frozen Phase 11.10 parameter entry is invalid.")
        metric, phase = key.split(":", 1)
        threshold = raw.get("combined_score_threshold")
        persistence = raw.get("minimum_abnormal_run_seconds")
        if (
            (metric, phase) not in expected
            or isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not math.isfinite(threshold)
            or threshold <= 0
            or isinstance(persistence, bool)
            or not isinstance(persistence, int)
            or persistence < 0
        ):
            raise ValueError(f"Frozen Phase 11.10 parameters are invalid for {key}.")
        parsed[(metric, phase)] = (float(threshold), persistence)
    if set(parsed) != expected:
        raise ValueError("Frozen Phase 11.10 configuration is missing metric sessions.")
    return parsed


def _readonly_connection(database_path: Path) -> sqlite3.Connection:
    if not database_path.is_file():
        raise FileNotFoundError(f"Telemetry database does not exist: {database_path}")
    uri = f"{database_path.resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def _ensure_sidecar(database_path: Path) -> Path:
    sidecar_path = shadow_database_path(database_path)
    sidecar_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(sidecar_path, timeout=5)) as connection, connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS shadow_decisions (
                bucket_start_utc TEXT NOT NULL,
                bucket_end_utc TEXT NOT NULL,
                trading_date TEXT NOT NULL,
                session_phase TEXT NOT NULL,
                slot_start_local TEXT NOT NULL,
                data_origin TEXT NOT NULL,
                metric TEXT NOT NULL CHECK (metric IN ('cpu', 'ram', 'tps')),
                official_status TEXT NOT NULL,
                official_score REAL,
                experimental_status TEXT NOT NULL,
                readiness_state TEXT NOT NULL,
                direction TEXT,
                score REAL,
                threshold REAL,
                baseline_bucket_count INTEGER NOT NULL,
                baseline_median REAL,
                target_median REAL,
                agreement TEXT NOT NULL,
                detection_timestamp_utc TEXT NOT NULL,
                detection_delay_seconds REAL,
                explanation TEXT NOT NULL,
                target_contaminated INTEGER NOT NULL CHECK (
                    target_contaminated IN (0, 1)
                ),
                isolation_forest_status TEXT NOT NULL DEFAULT 'NOT_RUN',
                isolation_forest_score REAL,
                isolation_forest_outlier_pct REAL,
                isolation_forest_direction TEXT,
                model_agreement TEXT NOT NULL DEFAULT 'UNAVAILABLE',
                model_training_sample_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (data_origin, bucket_start_utc, metric)
            )
            """
        )
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(shadow_decisions)")
        }
        additions = {
            "isolation_forest_status": "TEXT NOT NULL DEFAULT 'NOT_RUN'",
            "isolation_forest_score": "REAL",
            "isolation_forest_outlier_pct": "REAL",
            "isolation_forest_direction": "TEXT",
            "model_agreement": "TEXT NOT NULL DEFAULT 'UNAVAILABLE'",
            "model_training_sample_count": "INTEGER NOT NULL DEFAULT 0",
        }
        for column, definition in additions.items():
            if column not in columns:
                connection.execute(
                    f"ALTER TABLE shadow_decisions "
                    f"ADD COLUMN {column} {definition}"
                )
    return sidecar_path


def _metric_values(
    connection: sqlite3.Connection,
    bucket_start: str,
    bucket_end: str,
    *,
    expected_phase: str,
    expected_origin: str,
    allow_injected: bool,
) -> tuple[dict[str, list[float]], bool, str | None] | None:
    rows = connection.execute(
        """
        SELECT timestamp_utc, cpu_utilization_pct, ram_utilization_pct,
               transaction_throughput_tps, workload_context_json
        FROM telemetry_samples
        WHERE timestamp_utc >= ? AND timestamp_utc < ?
        ORDER BY timestamp_utc
        """,
        (bucket_start, bucket_end),
    ).fetchall()
    if len(rows) != WINDOW_SECONDS:
        return None
    first = datetime.fromisoformat(bucket_start).astimezone(timezone.utc)
    values = {metric: [] for metric in METRICS}
    contaminated = False
    injection_start: str | None = None
    for index, row in enumerate(rows):
        timestamp = datetime.fromisoformat(row["timestamp_utc"])
        if (
            timestamp.tzinfo is None
            or timestamp.utcoffset() != timedelta(0)
            or timestamp.microsecond
            or timestamp.astimezone(timezone.utc) != first + timedelta(seconds=index)
        ):
            return None
        try:
            context = json.loads(row["workload_context_json"])
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(context, dict):
            return None
        phase = context.get("session_phase")
        if phase == "midday":
            phase = "active_trading"
        origin = context.get("data_origin")
        if origin is None:
            origin = (
                "accelerated_simulation"
                if context.get("simulation_speed", 1) != 1
                else expected_origin
            )
        if phase != expected_phase or origin != expected_origin:
            return None
        injected = context.get("anomaly_injected") is True
        if injected:
            contaminated = True
            if injection_start is None:
                injection_start = timestamp.isoformat()
            if not allow_injected:
                return None
        raw_values = (
            row["cpu_utilization_pct"],
            row["ram_utilization_pct"],
            row["transaction_throughput_tps"],
        )
        for metric, raw_value in zip(METRICS, raw_values):
            try:
                value = float(raw_value)
            except (TypeError, ValueError, OverflowError):
                return None
            upper_bound = 100.0 if metric in ("cpu", "ram") else None
            if (
                not math.isfinite(value)
                or value < 0
                or (upper_bound is not None and value > upper_bound)
                or (metric == "tps" and not value.is_integer())
            ):
                return None
            values[metric].append(value)
    return values, contaminated, injection_start


def _baseline_buckets(
    connection: sqlite3.Connection,
    target: sqlite3.Row,
    metric: str,
    reference_origin: str,
) -> list[list[float]]:
    rows = connection.execute(
        """
        SELECT bucket.bucket_start_utc, bucket.bucket_end_utc
        FROM telemetry_buckets_15m AS bucket
        WHERE bucket.data_origin = ?
          AND bucket.trading_date < ?
          AND bucket.session_phase = ?
          AND bucket.slot_start_local = ?
          AND bucket.is_complete = 1
          AND bucket.is_contaminated = 0
          AND bucket.is_trading_day = 1
          AND bucket.confirmed_anomalous = 0
          AND bucket.structural_invalid_count = 0
          AND bucket.duplicate_second_count = 0
          AND bucket.injected_sample_count = 0
          AND bucket.unique_second_count = 900
          AND bucket.coverage_pct = 100
          AND NOT EXISTS (
              SELECT 1 FROM metric_bucket_decisions_15m AS prior
              WHERE prior.data_origin = bucket.data_origin
                AND prior.bucket_start_utc = bucket.bucket_start_utc
                AND prior.metric = ?
                AND prior.status IN ('HIGH_ANOMALY', 'LOW_ANOMALY')
          )
        ORDER BY bucket.trading_date DESC, bucket.bucket_start_utc DESC
        LIMIT 28
        """,
        (
            reference_origin,
            target["trading_date"],
            target["session_phase"],
            target["slot_start_local"],
            metric,
        ),
    ).fetchall()
    valid: list[list[float]] = []
    for row in rows:
        extracted = _metric_values(
            connection,
            row["bucket_start_utc"],
            row["bucket_end_utc"],
            expected_phase=target["session_phase"],
            expected_origin=reference_origin,
            allow_injected=False,
        )
        if extracted is not None:
            valid.append(extracted[0][metric])
        if len(valid) == 7:
            break
    return valid


def _baseline_joint_samples(
    connection: sqlite3.Connection,
    target: sqlite3.Row,
    reference_origin: str,
) -> np.ndarray:
    """Return identical clean CPU/RAM/TPS records from the seven matched slots."""
    rows = connection.execute(
        """
        SELECT bucket.bucket_start_utc, bucket.bucket_end_utc
        FROM telemetry_buckets_15m AS bucket
        WHERE bucket.data_origin = ?
          AND bucket.trading_date < ?
          AND bucket.session_phase = ?
          AND bucket.slot_start_local = ?
          AND bucket.is_complete = 1
          AND bucket.is_contaminated = 0
          AND bucket.is_trading_day = 1
          AND bucket.confirmed_anomalous = 0
          AND bucket.structural_invalid_count = 0
          AND bucket.duplicate_second_count = 0
          AND bucket.injected_sample_count = 0
          AND bucket.unique_second_count = 900
          AND bucket.coverage_pct = 100
          AND NOT EXISTS (
              SELECT 1 FROM metric_bucket_decisions_15m AS prior
              WHERE prior.data_origin = bucket.data_origin
                AND prior.bucket_start_utc = bucket.bucket_start_utc
                AND prior.status IN ('HIGH_ANOMALY', 'LOW_ANOMALY')
          )
        ORDER BY bucket.trading_date DESC, bucket.bucket_start_utc DESC
        LIMIT 28
        """,
        (
            reference_origin,
            target["trading_date"],
            target["session_phase"],
            target["slot_start_local"],
        ),
    ).fetchall()
    samples: list[tuple[float, float, float]] = []
    selected_buckets = 0
    for row in rows:
        extracted = _metric_values(
            connection,
            row["bucket_start_utc"],
            row["bucket_end_utc"],
            expected_phase=target["session_phase"],
            expected_origin=reference_origin,
            allow_injected=False,
        )
        if extracted is None:
            continue
        values, _, _ = extracted
        samples.extend(
            zip(values["cpu"], values["ram"], values["tps"], strict=True)
        )
        selected_buckets += 1
        if selected_buckets == 7:
            break
    return np.asarray(samples, dtype=np.float64).reshape((-1, 3))


def _database_origin(connection: sqlite3.Connection) -> str:
    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    if "historical_dataset_metadata" in tables:
        return "historical_synthetic"
    if "simulation_mode_metadata" in tables:
        return "accelerated_simulation"
    return "live"


def _official_decisions(
    connection: sqlite3.Connection, target: sqlite3.Row
) -> dict[str, sqlite3.Row]:
    rows = connection.execute(
        """
        SELECT metric, status, readiness_state, score
        FROM metric_bucket_decisions_15m
        WHERE data_origin = ? AND bucket_start_utc = ?
        ORDER BY decided_at_utc DESC
        """,
        (target["data_origin"], target["bucket_start_utc"]),
    ).fetchall()
    latest: dict[str, sqlite3.Row] = {}
    for row in rows:
        latest.setdefault(row["metric"], row)
    return latest


def process_shadow_completed_buckets(database_path: str | Path) -> int:
    """Score each complete persisted bucket once; the primary DB is read-only."""
    database = Path(database_path)
    parameters = _load_frozen_parameters()
    configured_baseline = baseline_database_path()
    if configured_baseline is not None and not configured_baseline.is_file():
        raise FileNotFoundError(
            f"Configured Phase 11.15 baseline database is missing: "
            f"{configured_baseline}"
        )
    sidecar_path = _ensure_sidecar(database)
    scored_count = 0
    with ExitStack() as stack:
        source = stack.enter_context(closing(_readonly_connection(database)))
        sidecar = stack.enter_context(
            closing(sqlite3.connect(sidecar_path, timeout=5))
        )
        reference = (
            source
            if configured_baseline is None
            or configured_baseline.resolve() == database.resolve()
            else stack.enter_context(
                closing(_readonly_connection(configured_baseline))
            )
        )
        reference.row_factory = sqlite3.Row
        source_tables = {
            row[0]
            for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        required = {
            "telemetry_samples",
            "telemetry_buckets_15m",
            "metric_bucket_decisions_15m",
        }
        if not required.issubset(source_tables):
            raise RuntimeError("Telemetry database lacks completed-bucket schemas.")
        reference_tables = {
            row[0]
            for row in reference.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if not required.issubset(reference_tables):
            raise RuntimeError(
                "Historical baseline database lacks the required bucket schemas."
            )
        reference_origin = _database_origin(reference)
        targets = source.execute(
            """
            SELECT bucket_start_utc, bucket_end_utc, trading_date,
                   session_phase, slot_start_local, data_origin
            FROM telemetry_buckets_15m
            WHERE is_complete = 1 AND is_trading_day = 1
            ORDER BY bucket_start_utc
            """
        ).fetchall()
        for target in targets:
            done = sidecar.execute(
                """
                SELECT COUNT(*) FROM shadow_decisions
                WHERE data_origin = ? AND bucket_start_utc = ?
                  AND isolation_forest_status != 'NOT_RUN'
                  AND official_status NOT IN (
                      'LEGACY_NOT_SHOWN', 'NOT_DISPLAYED'
                  )
                """,
                (target["data_origin"], target["bucket_start_utc"]),
            ).fetchone()[0]
            if done == len(METRICS):
                continue
            target_values = _metric_values(
                source,
                target["bucket_start_utc"],
                target["bucket_end_utc"],
                expected_phase=target["session_phase"],
                expected_origin=target["data_origin"],
                allow_injected=True,
            )
            if target_values is None:
                continue
            values_by_metric, target_contaminated, injection_start = target_values
            baselines = {
                metric: _baseline_buckets(
                    reference, target, metric, reference_origin
                )
                for metric in METRICS
            }
            joint_baseline = _baseline_joint_samples(
                reference, target, reference_origin
            )
            if joint_baseline.shape[0] >= 7 * WINDOW_SECONDS:
                isolation_forest = make_pipeline(
                    StandardScaler(),
                    IsolationForest(
                        n_estimators=100,
                        contamination="auto",
                        random_state=42,
                        n_jobs=1,
                    ),
                )
                isolation_forest.fit(joint_baseline)
                target_joint = np.column_stack(
                    tuple(values_by_metric[metric] for metric in METRICS)
                )
                isolation_scores = isolation_forest.decision_function(target_joint)
                outliers = isolation_forest.predict(target_joint) == -1
                isolation_score = float(-np.mean(isolation_scores))
                isolation_outlier_pct = float(np.mean(outliers) * 100)
                isolation_status = (
                    "HIGH_ANOMALY" if float(np.mean(isolation_scores)) < 0
                    else "NORMAL"
                )
            else:
                isolation_forest = None
                isolation_score = None
                isolation_outlier_pct = None
                isolation_status = (
                    "WARMING_UP"
                    if joint_baseline.shape[0] >= 3 * WINDOW_SECONDS
                    else "INSUFFICIENT_DATA"
                )
            evidence = {}
            readiness = {}
            for metric in METRICS:
                count = len(baselines[metric])
                readiness[metric] = (
                    "BASELINE_READY"
                    if count >= 7
                    else "WARMING_UP"
                    if count >= 3
                    else "INSUFFICIENT_DATA"
                )
                if count >= 7:
                    metric_reference = build_metric_reference(metric, baselines[metric])
                    evidence[metric] = score_bucket_evidence(
                        metric, values_by_metric[metric], metric_reference
                    )
            official = _official_decisions(source, target)
            pending_rows = []
            now = datetime.now(timezone.utc).isoformat()
            detected_at = datetime.fromisoformat(now)
            for metric in METRICS:
                official_row = official.get(metric)
                official_status = (
                    official_row["status"] if official_row else "UNAVAILABLE"
                )
                official_score = official_row["score"] if official_row else None
                count = len(baselines[metric])
                if metric not in evidence:
                    status = readiness[metric]
                    direction = None
                    score = threshold = None
                    median = statistics.median(values_by_metric[metric])
                    explanation = (
                        f"Only {count} complete, clean, comparable historical "
                        f"buckets are available; seven are required."
                    )
                    agreement = "UNAVAILABLE"
                    model_agreement = "UNAVAILABLE"
                else:
                    threshold, minimum_run = parameters[
                        (metric, target["session_phase"])
                    ]
                    detection = combined_detection(
                        metric,
                        evidence,
                        threshold=threshold,
                        minimum_abnormal_run_seconds=minimum_run,
                    )
                    status = detection.status
                    direction = detection.direction
                    score = detection.score
                    median = statistics.median(values_by_metric[metric])
                    explanation = detection.reason
                    official_comparable = official_status in (
                        "NORMAL",
                        "HIGH_ANOMALY",
                        "LOW_ANOMALY",
                    )
                    official_anomalous = official_status in (
                        "HIGH_ANOMALY",
                        "LOW_ANOMALY",
                    )
                    experimental_anomalous = status in (
                        "HIGH_ANOMALY",
                        "LOW_ANOMALY",
                    )
                    if not official_comparable:
                        agreement = "UNAVAILABLE"
                    elif official_anomalous == experimental_anomalous and (
                        not official_anomalous or official_status == status
                    ):
                        agreement = "AGREE"
                    else:
                        agreement = "DISAGREE"
                    if isolation_status not in (
                        "NORMAL",
                        "HIGH_ANOMALY",
                        "LOW_ANOMALY",
                    ):
                        model_agreement = "UNAVAILABLE"
                    elif (isolation_status == "HIGH_ANOMALY") == experimental_anomalous:
                        model_agreement = "AGREE"
                    else:
                        model_agreement = "DISAGREE"
                isolation_direction = None
                if isolation_status == "HIGH_ANOMALY":
                    baseline_metric_median = (
                        statistics.median(
                            value
                            for bucket in baselines[metric]
                            for value in bucket
                        )
                        if baselines[metric]
                        else None
                    )
                    if baseline_metric_median is not None:
                        isolation_direction = (
                            "HIGH" if median >= baseline_metric_median else "LOW"
                        )
                delay_seconds = None
                if injection_start is not None and target["data_origin"] == "live":
                    delay_seconds = max(
                        0.0,
                        (
                            detected_at
                            - datetime.fromisoformat(injection_start)
                        ).total_seconds(),
                    )
                pending_rows.append(
                    (
                        target["bucket_start_utc"],
                        target["bucket_end_utc"],
                        target["trading_date"],
                        target["session_phase"],
                        target["slot_start_local"],
                        target["data_origin"],
                        metric,
                        official_status,
                        official_score,
                        status,
                        readiness[metric],
                        direction,
                        score,
                        threshold,
                        count,
                        (
                            statistics.median(
                                statistics.median(bucket)
                                for bucket in baselines[metric]
                            )
                            if baselines[metric]
                            else None
                        ),
                        median,
                        agreement,
                        now,
                        delay_seconds,
                        explanation,
                        int(target_contaminated),
                        isolation_status,
                        isolation_score,
                        isolation_outlier_pct,
                        isolation_direction,
                        model_agreement,
                        int(joint_baseline.shape[0]),
                    )
                )
            with sidecar:
                sidecar.executemany(
                    """
                    INSERT OR REPLACE INTO shadow_decisions (
                        bucket_start_utc, bucket_end_utc, trading_date,
                        session_phase, slot_start_local, data_origin, metric,
                        official_status, official_score, experimental_status,
                        readiness_state, direction, score, threshold,
                        baseline_bucket_count, baseline_median, target_median,
                        agreement, detection_timestamp_utc,
                        detection_delay_seconds, explanation, target_contaminated,
                        isolation_forest_status, isolation_forest_score,
                        isolation_forest_outlier_pct, isolation_forest_direction,
                        model_agreement, model_training_sample_count
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    pending_rows,
                )
            scored_count += len(pending_rows)
    return scored_count


def read_shadow_results(
    database_path: str | Path, *, limit: int = 20
) -> dict[str, Any]:
    """Return stored shadow results without running either detector."""
    enabled = shadow_enabled()
    configured_baseline = baseline_database_path()
    baseline_available = (
        configured_baseline is None or configured_baseline.is_file()
    )
    if configured_baseline is not None and not baseline_available:
        message = (
            f"Configured synthetic history database is missing: "
            f"{configured_baseline}"
        )
    elif configured_baseline is not None:
        message = "Waiting for the worker to process a complete live target window."
    else:
        message = "The worker has not created detector results yet."
    result: dict[str, Any] = {
        "enabled": enabled,
        "label": NOT_APPROVED_LABEL,
        "status": "DISABLED" if not enabled else "NOT_STARTED",
        "readiness_state": "INSUFFICIENT_DATA",
        "primary_model": PRIMARY_MODEL_LABEL,
        "comparison_model": COMPARISON_MODEL_LABEL,
        "data_mode": (
            "LIVE DEMO STREAM · SYNTHETIC HISTORICAL BASELINE"
            if configured_baseline is not None and baseline_available
            else "BASELINE NOT FOUND"
            if configured_baseline is not None
            else "PERSISTED TELEMETRY"
        ),
        "message": "Demo scoring is disabled." if not enabled else message,
        "items": [],
    }
    if not baseline_available:
        result["status"] = "INSUFFICIENT_DATA"
        result["readiness_state"] = "INSUFFICIENT_DATA"
        return result
    if not enabled:
        return result
    sidecar_path = shadow_database_path(database_path)
    if not sidecar_path.is_file():
        return result
    with closing(sqlite3.connect(
        f"{sidecar_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5
    )) as connection:
        connection.row_factory = sqlite3.Row
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "shadow_decisions" not in tables:
            return result
        rows = connection.execute(
            """
            SELECT * FROM shadow_decisions
            ORDER BY bucket_start_utc DESC, metric
            LIMIT ?
            """,
            (limit * len(METRICS),),
        ).fetchall()
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (row["data_origin"], row["bucket_start_utc"])
        item = grouped.setdefault(
            key,
            {
                "bucket_start_utc": row["bucket_start_utc"],
                "bucket_end_utc": row["bucket_end_utc"],
                "trading_date": row["trading_date"],
                "session_phase": row["session_phase"],
                "slot_start_local": row["slot_start_local"],
                "data_origin": row["data_origin"],
                "target_contaminated": bool(row["target_contaminated"]),
                "metrics": {},
            },
        )
        item["metrics"][row["metric"]] = {
            "official_status": row["official_status"],
            "official_score": row["official_score"],
            "experimental_status": row["experimental_status"],
            "score": row["score"],
            "threshold": row["threshold"],
            "readiness_state": row["readiness_state"],
            "direction": row["direction"],
            "primary_status": row["experimental_status"],
            "primary_score": row["score"],
            "primary_threshold": row["threshold"],
            "baseline_bucket_count": row["baseline_bucket_count"],
            "baseline_median": row["baseline_median"],
            "target_median": row["target_median"],
            "agreement": row["agreement"],
            "isolation_forest_status": row["isolation_forest_status"],
            "isolation_forest_score": row["isolation_forest_score"],
            "isolation_forest_outlier_pct": row[
                "isolation_forest_outlier_pct"
            ],
            "isolation_forest_direction": row[
                "isolation_forest_direction"
            ],
            "model_agreement": row["model_agreement"],
            "model_training_sample_count": row[
                "model_training_sample_count"
            ],
            "detection_timestamp_utc": row["detection_timestamp_utc"],
            "detection_delay_seconds": row["detection_delay_seconds"],
            "explanation": row["explanation"],
        }
    items = list(grouped.values())[:limit]
    if items:
        readiness_values = {
            metric["readiness_state"]
            for metric in items[0]["metrics"].values()
        }
        readiness_state = (
            "BASELINE_READY"
            if readiness_values == {"BASELINE_READY"}
            else "WARMING_UP"
            if "WARMING_UP" in readiness_values
            else "INSUFFICIENT_DATA"
        )
        message = (
            "Phase 11.10 is primary for this demo; Isolation Forest is the "
            "same-window comparison. Persisted output remains separate from "
            "official alert storage."
        )
    else:
        readiness_state = "INSUFFICIENT_DATA"
        message = "No complete, structurally valid 15-minute target bucket is available."
    return {
        **result,
        "status": "READY" if readiness_state == "BASELINE_READY" else readiness_state,
        "readiness_state": readiness_state,
        "primary_model": PRIMARY_MODEL_LABEL,
        "comparison_model": COMPARISON_MODEL_LABEL,
        "data_mode": (
            "DISPOSABLE TEST FIXTURE — NOT LIVE TELEMETRY"
            if items
            and all(
                item["data_origin"] == "historical_synthetic"
                for item in items
            )
            else "LIVE DEMO STREAM · SYNTHETIC HISTORICAL BASELINE"
            if configured_baseline is not None
            else "PERSISTED TELEMETRY"
        ),
        "message": message,
        "items": items,
    }


def start_shadow_analysis_scheduler(
    database_path: Path,
) -> tuple[threading.Event, threading.Event, threading.Thread]:
    """Start independent event-driven shadow scoring; never blocks sample writes."""
    stop_event = threading.Event()
    trigger_event = threading.Event()

    def run() -> None:
        if not shadow_enabled():
            return
        trigger_event.set()
        while not stop_event.is_set():
            trigger_event.wait(timeout=1)
            if stop_event.is_set():
                break
            if not trigger_event.is_set():
                continue
            trigger_event.clear()
            try:
                count = process_shadow_completed_buckets(database_path)
                if count:
                    LOGGER.info(
                        "Phase 11.10 stored %d primary/comparison results in its sidecar.",
                        count,
                    )
            except Exception:
                LOGGER.exception("Phase 11.10 shadow analysis cycle failed.")

    thread = threading.Thread(
        target=run,
        name="experimental-shadow-15m",
        daemon=True,
    )
    thread.start()
    return stop_event, trigger_event, thread
