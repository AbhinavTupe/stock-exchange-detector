"""SQLite persistence for generated telemetry samples."""

from contextlib import closing
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from telemetry.detector import (
    BaselineState,
    CpuAnomalyDetector,
    DetectionResult,
    MINIMUM_BASELINE_SAMPLES,
    ReferenceBaselineState,
)
from telemetry.generator import TelemetrySample
from telemetry.postgres_mirror import sqlite_write_connection

ALERT_RECOVERY_SAMPLES = 3
MAX_DEMO_INJECTION_SECONDS = 30
MAX_DEMO_CPU_DEVIATION_PCT = 30
MAX_DEMO_INJECTION_SIMULATED_SECONDS = 900
MAX_METRIC_DEMO_INJECTION_SECONDS = 1800


def _begin_immediate_write(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")


def initialize_simulation_database(
    database_path: str | Path, simulation_speed: int
) -> None:
    if simulation_speed <= 1:
        raise ValueError("An accelerated simulation database requires speed above 1x.")
    path = Path(database_path)
    if path.exists():
        with closing(sqlite3.connect(path)) as connection, connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if "historical_dataset_metadata" in tables:
                raise ValueError(
                    "The accelerated worker cannot use a historical dataset."
                )
            if "simulation_mode_metadata" not in tables and (
                "telemetry_samples" in tables
                and connection.execute(
                    "SELECT EXISTS(SELECT 1 FROM telemetry_samples)"
                ).fetchone()[0]
            ):
                raise ValueError(
                    "Refusing to adopt a populated, unmarked database for "
                    "accelerated simulation."
                )
            if "simulation_mode_metadata" in tables:
                existing_speed = connection.execute(
                    "SELECT simulation_speed FROM simulation_mode_metadata "
                    "WHERE singleton_id = 1"
                ).fetchone()
                if existing_speed is not None and existing_speed[0] != simulation_speed:
                    raise ValueError(
                        "Simulation database speed does not match configured speed."
                    )

    initialize_database(path)
    with sqlite_write_connection(path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS simulation_mode_metadata (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                origin TEXT NOT NULL CHECK (origin = 'accelerated_simulation'),
                simulation_speed INTEGER NOT NULL CHECK (simulation_speed > 1),
                created_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO simulation_mode_metadata (
                singleton_id, origin, simulation_speed, created_at_utc
            ) VALUES (1, 'accelerated_simulation', ?, ?)
            """,
            (simulation_speed, datetime.now(timezone.utc).isoformat()),
        )


def initialize_database(database_path: str | Path) -> None:
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite_write_connection(path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_samples (
                timestamp_utc TEXT PRIMARY KEY,
                source_label TEXT NOT NULL CHECK (source_label = 'NSE_SIM'),
                cpu_utilization_pct REAL NOT NULL
                    CHECK (cpu_utilization_pct >= 0 AND cpu_utilization_pct <= 100),
                ram_utilization_pct REAL NOT NULL
                    CHECK (ram_utilization_pct >= 0 AND ram_utilization_pct <= 100),
                transaction_throughput_tps INTEGER NOT NULL
                    CHECK (transaction_throughput_tps >= 0),
                workload_context_json TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS detector_state (
                context_key TEXT PRIMARY KEY,
                cpu_history_json TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL,
                residual_history_json TEXT NOT NULL DEFAULT '[]',
                configuration_json TEXT NOT NULL DEFAULT '{}',
                baseline_quarantine_json TEXT NOT NULL DEFAULT '[]',
                last_evaluation_utc TEXT,
                suspect_residual_history_json TEXT NOT NULL DEFAULT '[]'
            )
            """
        )
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(detector_state)")
        }
        if "residual_history_json" not in columns:
            connection.execute(
                "ALTER TABLE detector_state ADD COLUMN residual_history_json "
                "TEXT NOT NULL DEFAULT '[]'"
            )
        if "configuration_json" not in columns:
            connection.execute(
                "ALTER TABLE detector_state ADD COLUMN configuration_json "
                "TEXT NOT NULL DEFAULT '{}'"
            )
        if "baseline_quarantine_json" not in columns:
            connection.execute(
                "ALTER TABLE detector_state ADD COLUMN baseline_quarantine_json "
                "TEXT NOT NULL DEFAULT '[]'"
            )
        if "last_evaluation_utc" not in columns:
            connection.execute(
                "ALTER TABLE detector_state ADD COLUMN last_evaluation_utc TEXT"
            )
        if "suspect_residual_history_json" not in columns:
            connection.execute(
                "ALTER TABLE detector_state ADD COLUMN "
                "suspect_residual_history_json TEXT NOT NULL DEFAULT '[]'"
            )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS detector_baseline_readiness (
                context_key TEXT PRIMARY KEY,
                reference_ready INTEGER NOT NULL CHECK (reference_ready IN (0, 1)),
                readiness_reason TEXT NOT NULL,
                observation_count INTEGER NOT NULL,
                reference_start_utc TEXT NOT NULL,
                reference_end_utc TEXT NOT NULL,
                calendar_source TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS anomaly_events (
                timestamp_utc TEXT PRIMARY KEY,
                host_label TEXT NOT NULL,
                source_label TEXT NOT NULL,
                actual_cpu_pct REAL NOT NULL,
                expected_cpu_pct REAL NOT NULL,
                dynamic_threshold_pct REAL NOT NULL,
                anomaly_score REAL NOT NULL,
                severity TEXT NOT NULL,
                explanation TEXT NOT NULL,
                workload_context_key TEXT NOT NULL DEFAULT '',
                last_timestamp_utc TEXT NOT NULL DEFAULT '',
                sample_count INTEGER NOT NULL DEFAULT 1,
                max_anomaly_score REAL NOT NULL DEFAULT 0,
                closed_at_utc TEXT
            )
            """
        )
        event_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(anomaly_events)")
        }
        event_additions = {
            "workload_context_key": "TEXT NOT NULL DEFAULT ''",
            "last_timestamp_utc": "TEXT NOT NULL DEFAULT ''",
            "sample_count": "INTEGER NOT NULL DEFAULT 1",
            "max_anomaly_score": "REAL NOT NULL DEFAULT 0",
            "closed_at_utc": "TEXT",
        }
        for column, definition in event_additions.items():
            if column not in event_columns:
                connection.execute(
                    f"ALTER TABLE anomaly_events ADD COLUMN {column} {definition}"
                )
        connection.execute(
            """
            UPDATE anomaly_events
            SET last_timestamp_utc = timestamp_utc,
                max_anomaly_score = anomaly_score
            WHERE last_timestamp_utc = '' OR max_anomaly_score = 0
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS anomaly_observations (
                timestamp_utc TEXT PRIMARY KEY,
                workload_context_key TEXT NOT NULL,
                actual_cpu_pct REAL NOT NULL,
                expected_cpu_pct REAL NOT NULL,
                residual_pct REAL NOT NULL,
                dynamic_threshold_pct REAL NOT NULL,
                anomaly_score REAL NOT NULL,
                severity TEXT NOT NULL,
                explanation TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS anomaly_alert_state (
                workload_context_key TEXT PRIMARY KEY,
                active_event_timestamp_utc TEXT,
                normal_samples_since_alert INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS demo_injection_state (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                injection_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK (
                    status IN ('pending', 'active', 'completed', 'stopped', 'expired')
                ),
                requested_at_utc TEXT NOT NULL,
                expires_at_utc TEXT NOT NULL,
                started_at_utc TEXT,
                stopped_at_utc TEXT,
                duration_seconds INTEGER NOT NULL
                    CHECK (duration_seconds >= 5 AND duration_seconds <= 30),
                cpu_deviation_pct REAL NOT NULL
                    CHECK (cpu_deviation_pct >= 5 AND cpu_deviation_pct <= 30),
                samples_injected INTEGER NOT NULL DEFAULT 0,
                last_sample_utc TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS metric_demo_injections (
                injection_id TEXT PRIMARY KEY,
                status TEXT NOT NULL CHECK (
                    status IN (
                        'pending', 'active', 'completed', 'stopped',
                        'expired', 'failed'
                    )
                ),
                requested_at_utc TEXT NOT NULL,
                scheduled_start_utc TEXT,
                started_at_utc TEXT,
                stopped_at_utc TEXT,
                duration_seconds INTEGER NOT NULL
                    CHECK (duration_seconds >= 1 AND duration_seconds <= 1800),
                actual_duration_seconds REAL NOT NULL DEFAULT 0
                    CHECK (actual_duration_seconds >= 0),
                metric_targets_json TEXT NOT NULL,
                samples_injected INTEGER NOT NULL DEFAULT 0
                    CHECK (samples_injected >= 0),
                metric_sample_counts_json TEXT NOT NULL DEFAULT '{}',
                first_sample_utc TEXT,
                last_sample_utc TEXT,
                execution_error TEXT
            )
            """
        )
        injection_columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(demo_injection_state)"
            )
        }
        if "duration_simulated_seconds" not in injection_columns:
            connection.execute(
                "ALTER TABLE demo_injection_state ADD COLUMN "
                "duration_simulated_seconds INTEGER NOT NULL DEFAULT 10"
            )
        if "first_sample_utc" not in injection_columns:
            connection.execute(
                "ALTER TABLE demo_injection_state ADD COLUMN first_sample_utc TEXT"
            )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS anomaly_analysis_15m (
                target_start_utc TEXT PRIMARY KEY,
                target_end_utc TEXT NOT NULL UNIQUE,
                reference_start_utc TEXT NOT NULL,
                reference_end_utc TEXT NOT NULL,
                session_label TEXT NOT NULL,
                reference_sample_count INTEGER NOT NULL,
                reference_usable_sample_count INTEGER NOT NULL,
                reference_expected_sample_count INTEGER NOT NULL,
                reference_raw_coverage_pct REAL NOT NULL,
                reference_coverage_pct REAL NOT NULL,
                target_sample_count INTEGER NOT NULL,
                target_expected_sample_count INTEGER NOT NULL,
                target_coverage_pct REAL NOT NULL,
                reference_cpu_mean_pct REAL,
                reference_cpu_median_pct REAL,
                reference_cpu_max_pct REAL,
                reference_cpu_mad_pct REAL,
                target_cpu_mean_pct REAL,
                target_cpu_median_pct REAL,
                target_cpu_max_pct REAL,
                target_cpu_mad_pct REAL,
                cpu_deviation_pct REAL,
                cpu_deviation_score REAL,
                cpu_variability_ratio REAL,
                reference_ram_mean_pct REAL,
                target_ram_mean_pct REAL,
                reference_throughput_mean_tps REAL,
                target_throughput_mean_tps REAL,
                anomaly_count INTEGER NOT NULL,
                sustained_anomaly_duration_seconds REAL NOT NULL,
                reference_excluded_count INTEGER NOT NULL,
                reference_contaminated INTEGER NOT NULL
                    CHECK (reference_contaminated IN (0, 1)),
                target_invalid_count INTEGER NOT NULL,
                reference_invalid_count INTEGER NOT NULL,
                target_duplicate_second_count INTEGER NOT NULL,
                reference_duplicate_second_count INTEGER NOT NULL,
                status TEXT NOT NULL CHECK (
                    status IN (
                        'INSUFFICIENT_DATA',
                        'INSUFFICIENT_REFERENCE',
                        'SESSION_MIXED',
                        'NORMAL',
                        'ANOMALOUS'
                    )
                ),
                explanation TEXT NOT NULL,
                analysis_timestamp_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS market_calendar_dates (
                local_date TEXT PRIMARY KEY,
                is_trading_day INTEGER NOT NULL
                    CHECK (is_trading_day IN (0, 1)),
                calendar_source TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry_buckets_15m (
                data_origin TEXT NOT NULL CHECK (
                    data_origin IN (
                        'live', 'historical_synthetic', 'accelerated_simulation'
                    )
                ),
                bucket_start_utc TEXT NOT NULL,
                bucket_end_utc TEXT NOT NULL,
                trading_date TEXT NOT NULL,
                session_phase TEXT NOT NULL CHECK (
                    session_phase IN ('opening', 'active_trading', 'closing')
                ),
                slot_start_local TEXT NOT NULL,
                sample_count INTEGER NOT NULL CHECK (sample_count >= 0),
                unique_second_count INTEGER NOT NULL
                    CHECK (unique_second_count >= 0),
                expected_sample_count INTEGER NOT NULL
                    CHECK (expected_sample_count = 900),
                coverage_pct REAL NOT NULL
                    CHECK (coverage_pct >= 0 AND coverage_pct <= 100),
                invalid_count INTEGER NOT NULL CHECK (invalid_count >= 0),
                duplicate_second_count INTEGER NOT NULL
                    CHECK (duplicate_second_count >= 0),
                structural_invalid_count INTEGER NOT NULL DEFAULT 0
                    CHECK (structural_invalid_count >= 0),
                injected_sample_count INTEGER NOT NULL
                    CHECK (injected_sample_count >= 0),
                cpu_valid_sample_count INTEGER NOT NULL DEFAULT 0
                    CHECK (cpu_valid_sample_count >= 0),
                ram_valid_sample_count INTEGER NOT NULL DEFAULT 0
                    CHECK (ram_valid_sample_count >= 0),
                throughput_valid_sample_count INTEGER NOT NULL DEFAULT 0
                    CHECK (throughput_valid_sample_count >= 0),
                cpu_mean_pct REAL,
                cpu_median_pct REAL,
                cpu_max_pct REAL,
                cpu_mad_pct REAL,
                ram_mean_pct REAL,
                ram_median_pct REAL,
                throughput_mean_tps REAL,
                throughput_median_tps REAL,
                is_complete INTEGER NOT NULL CHECK (is_complete IN (0, 1)),
                is_contaminated INTEGER NOT NULL CHECK (is_contaminated IN (0, 1)),
                is_trading_day INTEGER NOT NULL CHECK (is_trading_day IN (0, 1)),
                confirmed_anomalous INTEGER NOT NULL DEFAULT 0
                    CHECK (confirmed_anomalous IN (0, 1)),
                aggregated_at_utc TEXT NOT NULL,
                PRIMARY KEY (data_origin, bucket_start_utc)
            )
            """
        )
        bucket_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(telemetry_buckets_15m)")
        }
        bucket_additions = {
            "structural_invalid_count": "INTEGER NOT NULL DEFAULT 0",
            "cpu_valid_sample_count": "INTEGER NOT NULL DEFAULT 0",
            "ram_valid_sample_count": "INTEGER NOT NULL DEFAULT 0",
            "throughput_valid_sample_count": "INTEGER NOT NULL DEFAULT 0",
            "ram_median_pct": "REAL",
            "throughput_median_tps": "REAL",
        }
        for column, definition in bucket_additions.items():
            if column not in bucket_columns:
                connection.execute(
                    f"ALTER TABLE telemetry_buckets_15m "
                    f"ADD COLUMN {column} {definition}"
                )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cpu_bucket_baselines_15m (
                data_origin TEXT NOT NULL CHECK (
                    data_origin IN (
                        'live', 'historical_synthetic', 'accelerated_simulation'
                    )
                ),
                target_bucket_start_utc TEXT NOT NULL,
                trading_date TEXT NOT NULL,
                session_phase TEXT NOT NULL CHECK (
                    session_phase IN ('opening', 'active_trading', 'closing')
                ),
                slot_start_local TEXT NOT NULL,
                readiness_state TEXT NOT NULL CHECK (
                    readiness_state IN (
                        'INSUFFICIENT_DATA', 'WARMING_UP', 'BASELINE_READY'
                    )
                ),
                selected_bucket_count INTEGER NOT NULL
                    CHECK (selected_bucket_count >= 0 AND selected_bucket_count <= 7),
                candidate_trading_days_searched INTEGER NOT NULL
                    CHECK (candidate_trading_days_searched >= 0
                           AND candidate_trading_days_searched <= 28),
                cpu_median_pct REAL,
                cpu_mad_pct REAL,
                selected_bucket_starts_json TEXT NOT NULL,
                explanation TEXT NOT NULL,
                computed_at_utc TEXT NOT NULL,
                PRIMARY KEY (data_origin, target_bucket_start_utc)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS metric_bucket_decisions_15m (
                data_origin TEXT NOT NULL CHECK (
                    data_origin IN (
                        'live', 'historical_synthetic', 'accelerated_simulation'
                    )
                ),
                bucket_start_utc TEXT NOT NULL,
                bucket_end_utc TEXT NOT NULL,
                trading_date TEXT NOT NULL,
                session_phase TEXT NOT NULL CHECK (
                    session_phase IN ('opening', 'active_trading', 'closing')
                ),
                slot_start_local TEXT NOT NULL,
                metric TEXT NOT NULL CHECK (metric IN ('cpu', 'ram', 'tps')),
                readiness_state TEXT NOT NULL CHECK (
                    readiness_state IN (
                        'INSUFFICIENT_DATA', 'WARMING_UP', 'BASELINE_READY'
                    )
                ),
                status TEXT NOT NULL CHECK (
                    status IN (
                        'NORMAL', 'HIGH_ANOMALY', 'LOW_ANOMALY',
                        'INSUFFICIENT_DATA', 'WARMING_UP'
                    )
                ),
                scoring_version TEXT NOT NULL,
                score REAL,
                high_score REAL,
                low_score REAL,
                score_threshold REAL NOT NULL CHECK (score_threshold > 0),
                baseline_median REAL,
                baseline_mad REAL,
                robust_scale REAL,
                target_median REAL,
                expected_lower REAL,
                expected_upper REAL,
                selected_bucket_count INTEGER NOT NULL
                    CHECK (selected_bucket_count >= 0 AND selected_bucket_count <= 7),
                candidate_trading_days_searched INTEGER NOT NULL
                    CHECK (candidate_trading_days_searched >= 0
                           AND candidate_trading_days_searched <= 28),
                selected_bucket_starts_json TEXT NOT NULL,
                consecutive_anomaly_count INTEGER NOT NULL DEFAULT 0
                    CHECK (consecutive_anomaly_count >= 0),
                consecutive_anomaly_duration_seconds INTEGER NOT NULL DEFAULT 0
                    CHECK (consecutive_anomaly_duration_seconds >= 0),
                decision_reason TEXT NOT NULL,
                decided_at_utc TEXT NOT NULL,
                PRIMARY KEY (
                    data_origin, bucket_start_utc, metric, scoring_version
                )
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS short_window_decisions (
                data_origin TEXT NOT NULL CHECK (
                    data_origin IN (
                        'live', 'historical_synthetic', 'accelerated_simulation'
                    )
                ),
                window_start_utc TEXT NOT NULL,
                window_end_utc TEXT NOT NULL,
                trading_date TEXT NOT NULL,
                session_phase TEXT NOT NULL CHECK (
                    session_phase IN ('opening', 'active_trading', 'closing')
                ),
                slot_start_local TEXT NOT NULL,
                metric TEXT NOT NULL CHECK (metric IN ('cpu', 'ram', 'tps')),
                readiness_state TEXT NOT NULL CHECK (
                    readiness_state IN (
                        'INSUFFICIENT_DATA', 'WARMING_UP', 'BASELINE_READY'
                    )
                ),
                status TEXT NOT NULL CHECK (
                    status IN (
                        'NORMAL', 'EARLY_WARNING', 'INSUFFICIENT_DATA', 'WARMING_UP'
                    )
                ),
                sample_count INTEGER NOT NULL CHECK (sample_count >= 0),
                coverage_pct REAL NOT NULL CHECK (coverage_pct >= 0 AND coverage_pct <= 100),
                target_median REAL,
                baseline_median REAL,
                baseline_mad REAL,
                robust_scale REAL,
                score REAL,
                high_score REAL,
                low_score REAL,
                score_threshold REAL NOT NULL CHECK (score_threshold > 0),
                selected_bucket_count INTEGER NOT NULL CHECK (selected_bucket_count >= 0),
                drift_confirmed INTEGER NOT NULL CHECK (drift_confirmed IN (0, 1)),
                explanation TEXT NOT NULL,
                scoring_version TEXT NOT NULL,
                decided_at_utc TEXT NOT NULL,
                PRIMARY KEY (data_origin, window_start_utc, metric, scoring_version)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS official_bucket_decisions_15m (
                data_origin TEXT NOT NULL CHECK (
                    data_origin IN (
                        'live', 'historical_synthetic', 'accelerated_simulation'
                    )
                ),
                bucket_start_utc TEXT NOT NULL,
                bucket_end_utc TEXT NOT NULL,
                trading_date TEXT NOT NULL,
                session_phase TEXT NOT NULL CHECK (
                    session_phase IN ('opening', 'active_trading', 'closing')
                ),
                slot_start_local TEXT NOT NULL,
                readiness_state TEXT NOT NULL CHECK (
                    readiness_state IN (
                        'INSUFFICIENT_DATA', 'WARMING_UP', 'BASELINE_READY'
                    )
                ),
                status TEXT NOT NULL CHECK (
                    status IN (
                        'NORMAL', 'ANOMALOUS', 'INSUFFICIENT_DATA',
                        'WARMING_UP', 'PENDING_CONFIGURATION'
                    )
                ),
                scoring_version TEXT NOT NULL,
                score REAL,
                score_threshold REAL,
                baseline_median_pct REAL,
                baseline_mad_pct REAL,
                robust_scale_pct REAL,
                cpu_deviation_pct REAL,
                expected_lower_pct REAL,
                expected_upper_pct REAL,
                target_cpu_mean_pct REAL,
                target_cpu_median_pct REAL,
                target_cpu_max_pct REAL,
                high_utilization_pct REAL,
                decision_reason TEXT NOT NULL,
                decided_at_utc TEXT NOT NULL,
                PRIMARY KEY (data_origin, bucket_start_utc, scoring_version)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_telemetry_buckets_15m_comparable
            ON telemetry_buckets_15m (
                data_origin, session_phase, slot_start_local,
                trading_date DESC
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_metric_bucket_decisions_15m_lookup
            ON metric_bucket_decisions_15m (
                data_origin, metric, trading_date, session_phase,
                status, bucket_start_utc DESC
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_official_bucket_decisions_15m_filters
            ON official_bucket_decisions_15m (
                data_origin, trading_date, session_phase, status,
                bucket_end_utc DESC
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_anomaly_analysis_15m_end
            ON anomaly_analysis_15m(target_end_utc DESC)
            """
        )


def start_demo_injection(
    database_path: str | Path, duration_seconds: int, cpu_deviation_pct: float
) -> dict[str, Any]:
    if not 5 <= duration_seconds <= MAX_DEMO_INJECTION_SIMULATED_SECONDS:
        raise ValueError(
            "Demo injection duration must be between 5 and "
            f"{MAX_DEMO_INJECTION_SIMULATED_SECONDS} simulated seconds."
        )
    now = datetime.now(timezone.utc)
    requested_at = now.isoformat()
    expires_at = (now + timedelta(seconds=duration_seconds)).isoformat()
    injection_id = str(uuid4())
    with sqlite_write_connection(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        _begin_immediate_write(connection)
        existing = connection.execute(
            """
            SELECT status, expires_at_utc FROM demo_injection_state
            WHERE singleton_id = 1
            """
        ).fetchone()
        metric_injection = connection.execute(
            """
            SELECT 1 FROM metric_demo_injections
            WHERE status IN ('pending', 'active')
            LIMIT 1
            """
        ).fetchone()
        if (
            existing is not None
            and existing[0] in ("pending", "active")
            and existing[1] > requested_at
        ) or metric_injection is not None:
            raise RuntimeError("A demo CPU injection is already pending or active.")
        connection.execute(
            """
            INSERT INTO demo_injection_state (
                singleton_id, injection_id, status, requested_at_utc,
                expires_at_utc, started_at_utc, stopped_at_utc,
                duration_seconds, cpu_deviation_pct, samples_injected,
                last_sample_utc, duration_simulated_seconds, first_sample_utc
            ) VALUES (1, ?, 'pending', ?, ?, NULL, NULL, ?, ?, 0, NULL, ?, NULL)
            ON CONFLICT(singleton_id) DO UPDATE SET
                injection_id = excluded.injection_id,
                status = excluded.status,
                requested_at_utc = excluded.requested_at_utc,
                expires_at_utc = excluded.expires_at_utc,
                started_at_utc = NULL,
                stopped_at_utc = NULL,
                duration_seconds = excluded.duration_seconds,
                cpu_deviation_pct = excluded.cpu_deviation_pct,
                samples_injected = 0,
                last_sample_utc = NULL,
                duration_simulated_seconds = excluded.duration_simulated_seconds,
                first_sample_utc = NULL
            """,
            (
                injection_id,
                requested_at,
                expires_at,
                min(duration_seconds, MAX_DEMO_INJECTION_SECONDS),
                cpu_deviation_pct,
                duration_seconds,
            ),
        )
        return _demo_injection_row(
            connection.execute(
                "SELECT * FROM demo_injection_state WHERE singleton_id = 1"
            ).fetchone()
        )


def get_demo_injection_status(database_path: str | Path) -> dict[str, Any] | None:
    with sqlite3.connect(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM demo_injection_state WHERE singleton_id = 1"
        ).fetchone()
    return _demo_injection_row(row) if row is not None else None


def poll_demo_injection(database_path: str | Path) -> dict[str, Any] | None:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite_write_connection(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        _begin_immediate_write(connection)
        row = connection.execute(
            "SELECT * FROM demo_injection_state WHERE singleton_id = 1"
        ).fetchone()
        if row is None:
            return None
        if row["status"] not in ("pending", "active"):
            return None
        if row["status"] == "active" and row["samples_injected"] >= row[
            "duration_simulated_seconds"
        ]:
            final_status = "completed"
            connection.execute(
                """
                UPDATE demo_injection_state
                SET status = ?, stopped_at_utc = ?
                WHERE singleton_id = 1
                """,
                (final_status, now),
            )
            return None
        if row["expires_at_utc"] <= now:
            final_status = "completed" if row["status"] == "active" else "expired"
            connection.execute(
                """
                UPDATE demo_injection_state
                SET status = ?, stopped_at_utc = ?
                WHERE singleton_id = 1
                """,
                (final_status, now),
            )
            return None
        if row["status"] == "pending":
            connection.execute(
                """
                UPDATE demo_injection_state
                SET status = 'active', started_at_utc = ?
                WHERE singleton_id = 1
                """,
                (now,),
            )
            row = connection.execute(
                "SELECT * FROM demo_injection_state WHERE singleton_id = 1"
            ).fetchone()
        return _demo_injection_row(row)


def record_demo_injected_sample(
    database_path: str | Path, injection_id: str, timestamp_utc: str
) -> None:
    with sqlite_write_connection(database_path, timeout=5) as connection:
        connection.execute(
            """
            UPDATE demo_injection_state
            SET samples_injected = samples_injected + 1,
                first_sample_utc = COALESCE(first_sample_utc, ?),
                last_sample_utc = ?
            WHERE singleton_id = 1 AND injection_id = ?
              AND status IN ('active', 'stopped')
              AND (last_sample_utc IS NULL OR last_sample_utc < ?)
            """,
            (timestamp_utc, timestamp_utc, injection_id, timestamp_utc),
        )


def stop_demo_injection(database_path: str | Path) -> dict[str, Any] | None:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite_write_connection(database_path, timeout=5) as connection:
        _begin_immediate_write(connection)
        connection.execute(
            """
            UPDATE demo_injection_state
            SET status = 'stopped', stopped_at_utc = ?
            WHERE singleton_id = 1 AND status IN ('pending', 'active')
            """,
            (now,),
        )
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM demo_injection_state WHERE singleton_id = 1"
        ).fetchone()
    return _demo_injection_row(row) if row is not None else None


def start_metric_demo_injection(
    database_path: str | Path,
    duration_seconds: int,
    metric_targets: dict[str, dict[str, Any]],
    scheduled_start_utc: datetime | None = None,
) -> dict[str, Any]:
    if not 1 <= duration_seconds <= MAX_METRIC_DEMO_INJECTION_SECONDS:
        raise ValueError(
            "Metric injection duration must be between 1 and "
            f"{MAX_METRIC_DEMO_INJECTION_SECONDS} simulated seconds."
        )
    if not metric_targets or set(metric_targets) - {"cpu", "ram", "tps"}:
        raise ValueError("Select one or more supported metrics: cpu, ram, tps.")
    normalized_targets: dict[str, dict[str, Any]] = {}
    for metric, effect in metric_targets.items():
        direction = effect.get("direction")
        target_value = effect.get("target_value")
        if direction not in ("HIGH", "LOW"):
            raise ValueError(f"{metric.upper()} direction must be HIGH or LOW.")
        if not isinstance(target_value, (int, float)):
            raise ValueError(f"{metric.upper()} target must be numeric.")
        upper_bound = 100 if metric in ("cpu", "ram") else 10000
        if not 0 <= target_value <= upper_bound:
            raise ValueError(
                f"{metric.upper()} target must be between 0 and {upper_bound}; "
                "the requested value will not be clamped."
            )
        if metric == "tps" and int(target_value) != target_value:
            raise ValueError("TPS injection target must be a whole number.")
        normalized_targets[metric] = {
            "direction": direction,
            "target_value": target_value,
        }
    if scheduled_start_utc is not None:
        if (
            scheduled_start_utc.tzinfo is None
            or scheduled_start_utc.utcoffset() is None
        ):
            raise ValueError("scheduled_start_utc must be timezone-aware.")
        scheduled_start_utc = scheduled_start_utc.astimezone(timezone.utc)

    requested_at = datetime.now(timezone.utc).isoformat()
    injection_id = str(uuid4())
    with sqlite_write_connection(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        _begin_immediate_write(connection)
        legacy = connection.execute(
            """
            SELECT status, expires_at_utc FROM demo_injection_state
            WHERE singleton_id = 1
            """
        ).fetchone()
        existing = connection.execute(
            """
            SELECT 1 FROM metric_demo_injections
            WHERE status IN ('pending', 'active')
            LIMIT 1
            """
        ).fetchone()
        if (
            legacy is not None
            and legacy["status"] in ("pending", "active")
            and legacy["expires_at_utc"] > requested_at
        ) or existing is not None:
            raise RuntimeError("A demo injection is already pending or active.")
        connection.execute(
            """
            INSERT INTO metric_demo_injections (
                injection_id, status, requested_at_utc, scheduled_start_utc,
                duration_seconds, metric_targets_json, metric_sample_counts_json
            ) VALUES (?, 'pending', ?, ?, ?, ?, ?)
            """,
            (
                injection_id,
                requested_at,
                scheduled_start_utc.isoformat() if scheduled_start_utc else None,
                duration_seconds,
                json.dumps(normalized_targets, sort_keys=True),
                json.dumps({metric: 0 for metric in normalized_targets}),
            ),
        )
        row = connection.execute(
            "SELECT * FROM metric_demo_injections WHERE injection_id = ?",
            (injection_id,),
        ).fetchone()
    return _metric_demo_injection_row(row)


def get_metric_demo_injection_status(
    database_path: str | Path,
) -> dict[str, Any] | None:
    with sqlite3.connect(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            """
            SELECT * FROM metric_demo_injections
            ORDER BY requested_at_utc DESC LIMIT 1
            """
        ).fetchone()
    return _metric_demo_injection_row(row) if row is not None else None


def get_metric_demo_injection_by_id(
    database_path: str | Path, injection_id: str
) -> dict[str, Any] | None:
    with sqlite3.connect(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM metric_demo_injections WHERE injection_id = ?",
            (injection_id,),
        ).fetchone()
    return _metric_demo_injection_row(row) if row is not None else None


def poll_metric_demo_injection(
    database_path: str | Path, sample_timestamp: datetime
) -> dict[str, Any] | None:
    if sample_timestamp.tzinfo is None or sample_timestamp.utcoffset() is None:
        raise ValueError("sample_timestamp must be timezone-aware.")
    sample_time = sample_timestamp.astimezone(timezone.utc)
    sample_text = sample_time.isoformat()
    with sqlite_write_connection(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        _begin_immediate_write(connection)
        row = connection.execute(
            """
            SELECT * FROM metric_demo_injections
            WHERE status IN ('pending', 'active')
            ORDER BY requested_at_utc DESC LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        started = (
            datetime.fromisoformat(row["started_at_utc"])
            if row["started_at_utc"]
            else None
        )
        if (
            row["status"] == "active"
            and started is not None
            and sample_time >= started + timedelta(seconds=row["duration_seconds"])
        ):
            connection.execute(
                """
                UPDATE metric_demo_injections
                SET status = 'completed', stopped_at_utc = ?
                WHERE injection_id = ?
                """,
                (sample_text, row["injection_id"]),
            )
            return None
        scheduled = (
            datetime.fromisoformat(row["scheduled_start_utc"])
            if row["scheduled_start_utc"]
            else sample_time
        )
        if sample_time < scheduled:
            return None
        if row["status"] == "pending":
            connection.execute(
                """
                UPDATE metric_demo_injections
                SET status = 'active', started_at_utc = ?
                WHERE injection_id = ?
                """,
                (sample_text, row["injection_id"]),
            )
            row = connection.execute(
                "SELECT * FROM metric_demo_injections WHERE injection_id = ?",
                (row["injection_id"],),
            ).fetchone()
        return _metric_demo_injection_row(row)


def record_metric_demo_injected_sample(
    database_path: str | Path,
    injection_id: str,
    timestamp_utc: str,
    sample_interval_seconds: float,
) -> None:
    if sample_interval_seconds <= 0:
        raise ValueError("sample_interval_seconds must be greater than zero.")
    with sqlite_write_connection(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        _begin_immediate_write(connection)
        row = connection.execute(
            """
            SELECT metric_targets_json, metric_sample_counts_json
            FROM metric_demo_injections
            WHERE injection_id = ?
              AND (
                  status = 'active'
                  OR (status = 'stopped' AND ? <= stopped_at_utc)
              )
            """,
            (injection_id, timestamp_utc),
        ).fetchone()
        if row is None:
            return
        targets = json.loads(row["metric_targets_json"])
        counts = json.loads(row["metric_sample_counts_json"])
        for metric in targets:
            counts[metric] += 1
        connection.execute(
            """
            UPDATE metric_demo_injections
            SET samples_injected = samples_injected + 1,
                actual_duration_seconds = actual_duration_seconds + ?,
                metric_sample_counts_json = ?,
                first_sample_utc = COALESCE(first_sample_utc, ?),
                last_sample_utc = ?
            WHERE injection_id = ?
              AND (
                  status = 'active'
                  OR (status = 'stopped' AND ? <= stopped_at_utc)
              )
              AND (last_sample_utc IS NULL OR last_sample_utc < ?)
            """,
            (
                sample_interval_seconds,
                json.dumps(counts, sort_keys=True),
                timestamp_utc,
                timestamp_utc,
                injection_id,
                timestamp_utc,
                timestamp_utc,
            ),
        )


def stop_metric_demo_injection(
    database_path: str | Path,
) -> dict[str, Any] | None:
    with sqlite_write_connection(database_path, timeout=5) as connection:
        connection.row_factory = sqlite3.Row
        _begin_immediate_write(connection)
        active = connection.execute(
            """
            SELECT last_sample_utc, samples_injected, actual_duration_seconds
            FROM metric_demo_injections
            WHERE status = 'active'
            ORDER BY requested_at_utc DESC LIMIT 1
            """
        ).fetchone()
        stopped_at = datetime.now(timezone.utc)
        if active is not None and active["samples_injected"] > 0:
            sample_interval = (
                active["actual_duration_seconds"] / active["samples_injected"]
            )
            stopped_at = datetime.fromisoformat(active["last_sample_utc"]) + timedelta(
                seconds=sample_interval
            )
        connection.execute(
            """
            UPDATE metric_demo_injections
            SET status = 'stopped', stopped_at_utc = ?
            WHERE status IN ('pending', 'active')
            """,
            (stopped_at.isoformat(),),
        )
        row = connection.execute(
            """
            SELECT * FROM metric_demo_injections
            ORDER BY requested_at_utc DESC LIMIT 1
            """
        ).fetchone()
    return _metric_demo_injection_row(row) if row is not None else None


def _metric_demo_injection_row(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["metric_targets"] = json.loads(result.pop("metric_targets_json"))
    result["metric_sample_counts"] = json.loads(
        result.pop("metric_sample_counts_json")
    )
    return result


def _demo_injection_row(row: sqlite3.Row | tuple[Any, ...]) -> dict[str, Any]:
    keys = (
        "singleton_id",
        "injection_id",
        "status",
        "requested_at_utc",
        "expires_at_utc",
        "started_at_utc",
        "stopped_at_utc",
        "duration_seconds",
        "duration_simulated_seconds",
        "cpu_deviation_pct",
        "samples_injected",
        "first_sample_utc",
        "last_sample_utc",
    )
    if isinstance(row, sqlite3.Row):
        result = {key: row[key] for key in keys if key in row.keys()}
    else:
        result = dict(zip(keys, row, strict=False))
    result["duration_seconds"] = result.get(
        "duration_simulated_seconds", result.get("duration_seconds")
    )
    return result


def seed_detector_state(
    database_path: str | Path, reference_baselines: BaselineState
) -> None:
    readiness = getattr(reference_baselines, "readiness", {})
    reasons = getattr(reference_baselines, "readiness_reasons", {})
    counts = getattr(reference_baselines, "observation_counts", {})
    reference_start = getattr(reference_baselines, "reference_start_utc", None)
    reference_end = getattr(reference_baselines, "reference_end_utc", None)
    calendar_source = getattr(
        reference_baselines, "calendar_source", "legacy reference state"
    )
    default_timestamp = datetime.now(timezone.utc).isoformat()
    with sqlite_write_connection(database_path) as connection:
        for context_key, cpu_history in reference_baselines.items():
            ready = bool(
                readiness.get(
                    context_key,
                    len(cpu_history) >= MINIMUM_BASELINE_SAMPLES,
                )
            )
            reason = reasons.get(
                context_key,
                "Ready from existing baseline state."
                if ready
                else (
                    f"Only {len(cpu_history)} baseline observations; "
                    f"{MINIMUM_BASELINE_SAMPLES} are required."
                ),
            )
            count = int(counts.get(context_key, len(cpu_history)))
            start_value = (
                reference_start.isoformat()
                if isinstance(reference_start, datetime)
                else default_timestamp
            )
            end_value = (
                reference_end.isoformat()
                if isinstance(reference_end, datetime)
                else default_timestamp
            )
            existing_readiness = connection.execute(
                """
                SELECT reference_ready FROM detector_baseline_readiness
                WHERE context_key = ?
                """,
                (context_key,),
            ).fetchone()
            connection.execute(
                """
                INSERT OR IGNORE INTO detector_state (
                    context_key, cpu_history_json, updated_at_utc
                ) VALUES (?, ?, ?)
                """,
                (context_key, json.dumps(cpu_history), default_timestamp),
            )
            if existing_readiness and existing_readiness[0] == 0 and ready:
                connection.execute(
                    """
                    UPDATE detector_state
                    SET cpu_history_json = ?, residual_history_json = '[]',
                        baseline_quarantine_json = '[]',
                        suspect_residual_history_json = '[]',
                        last_evaluation_utc = NULL, updated_at_utc = ?
                    WHERE context_key = ?
                    """,
                    (json.dumps(cpu_history), default_timestamp, context_key),
                )
            if existing_readiness is None or existing_readiness[0] == 0:
                connection.execute(
                    """
                    INSERT INTO detector_baseline_readiness (
                        context_key, reference_ready, readiness_reason,
                        observation_count, reference_start_utc,
                        reference_end_utc, calendar_source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(context_key) DO UPDATE SET
                        reference_ready = excluded.reference_ready,
                        readiness_reason = excluded.readiness_reason,
                        observation_count = excluded.observation_count,
                        reference_start_utc = excluded.reference_start_utc,
                        reference_end_utc = excluded.reference_end_utc,
                        calendar_source = excluded.calendar_source
                    """,
                    (
                        context_key,
                        int(ready),
                        reason,
                        count,
                        start_value,
                        end_value,
                        calendar_source,
                    ),
                )


def _readiness_metadata(
    connection: sqlite3.Connection,
) -> tuple[dict[str, bool], dict[str, str]]:
    try:
        rows = connection.execute(
            """
            SELECT context_key, reference_ready, readiness_reason
            FROM detector_baseline_readiness
            """
        ).fetchall()
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error).lower():
            raise
        return {}, {}
    return (
        {context: bool(ready) for context, ready, _ in rows},
        {context: reason for context, _, reason in rows},
    )


def load_detector_state(database_path: str | Path) -> BaselineState:
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT context_key, cpu_history_json FROM detector_state"
        ).fetchall()
        readiness, reasons = _readiness_metadata(connection)
    histories = {context: json.loads(history) for context, history in rows}
    if readiness:
        return ReferenceBaselineState(
            histories,
            readiness=readiness,
            readiness_reasons=reasons,
            observation_counts={context: len(values) for context, values in histories.items()},
            reference_start_utc=datetime.min.replace(tzinfo=timezone.utc),
            reference_end_utc=datetime.min.replace(tzinfo=timezone.utc),
            calendar_source="persisted readiness metadata",
        )
    return histories


def load_market_calendar_dates(
    database_path: str | Path,
) -> dict[date, bool]:
    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "market_calendar_dates" not in tables:
            return {}
        rows = connection.execute(
            "SELECT local_date, is_trading_day FROM market_calendar_dates"
        ).fetchall()
    return {
        date.fromisoformat(local_date): bool(is_trading_day)
        for local_date, is_trading_day in rows
    }


def load_detector_runtime_state(
    database_path: str | Path,
) -> tuple[
    BaselineState,
    BaselineState,
    dict[str, float | int],
    BaselineState,
    dict[str, str],
    BaselineState,
]:
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT context_key, cpu_history_json, residual_history_json,
                   configuration_json, baseline_quarantine_json,
                   last_evaluation_utc, suspect_residual_history_json
            FROM detector_state
            """
        ).fetchall()
        readiness, readiness_reasons = _readiness_metadata(connection)
    baseline_values = {
        context: json.loads(history)
        for context, history, _, _, _, _, _ in rows
    }
    residuals = {
        context: json.loads(residual_history)
        for context, _, residual_history, _, _, _, _ in rows
    }
    configuration: dict[str, float | int] = {}
    for _, _, _, configuration_json, _, _, _ in rows:
        stored_configuration = json.loads(configuration_json)
        if stored_configuration:
            configuration = stored_configuration
            break
    quarantine = {
        context: json.loads(quarantine_json)
        for context, _, _, _, quarantine_json, _, _ in rows
    }
    last_evaluations = {
        context: last_evaluation
        for context, _, _, _, _, last_evaluation, _ in rows
        if last_evaluation is not None
    }
    suspect_history = {
        context: json.loads(suspect_json)
        for context, _, _, _, _, _, suspect_json in rows
    }
    baseline: BaselineState = baseline_values
    if readiness:
        baseline = ReferenceBaselineState(
            baseline_values,
            readiness=readiness,
            readiness_reasons=readiness_reasons,
            observation_counts={
                context: len(values) for context, values in baseline_values.items()
            },
            reference_start_utc=datetime.min.replace(tzinfo=timezone.utc),
            reference_end_utc=datetime.min.replace(tzinfo=timezone.utc),
            calendar_source="persisted readiness metadata",
        )
    return (
        baseline,
        residuals,
        configuration,
        quarantine,
        last_evaluations,
        suspect_history,
    )


def save_sample_and_detection(
    database_path: str | Path,
    sample: TelemetrySample,
    detection: DetectionResult,
    detector: CpuAnomalyDetector,
) -> bool:
    timestamp_utc = sample.timestamp.isoformat()
    context_history = detector.export_state()[detection.context_key]
    residual_history = detector.export_residual_history().get(
        detection.context_key, []
    )
    baseline_quarantine = detector.export_baseline_quarantine().get(
        detection.context_key, []
    )
    last_evaluation = detector.export_last_evaluation_timestamps().get(
        detection.context_key
    )
    suspect_history = detector.export_suspect_residual_history().get(
        detection.context_key, []
    )
    configuration = detector.export_configuration()
    with sqlite_write_connection(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc,
                source_label,
                cpu_utilization_pct,
                ram_utilization_pct,
                transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(timestamp_utc) DO NOTHING
            """,
            (
                timestamp_utc,
                sample.source_label,
                sample.cpu_utilization_pct,
                sample.ram_utilization_pct,
                sample.transaction_throughput_tps,
                json.dumps(sample.workload_context, sort_keys=True),
            ),
        )
        if cursor.rowcount == 0:
            existing = connection.execute(
                """
                SELECT source_label, cpu_utilization_pct, ram_utilization_pct,
                       transaction_throughput_tps, workload_context_json
                FROM telemetry_samples
                WHERE timestamp_utc = ?
                """,
                (timestamp_utc,),
            ).fetchone()
            expected = (
                sample.source_label,
                sample.cpu_utilization_pct,
                sample.ram_utilization_pct,
                sample.transaction_throughput_tps,
                json.dumps(sample.workload_context, sort_keys=True),
            )
            if existing != expected:
                raise ValueError(
                    "A different telemetry sample already uses this timestamp."
                )
            return False
        connection.execute(
            """
            INSERT INTO detector_state (
                context_key, cpu_history_json, updated_at_utc,
                residual_history_json, configuration_json,
                baseline_quarantine_json, last_evaluation_utc,
                suspect_residual_history_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(context_key) DO UPDATE SET
                cpu_history_json = excluded.cpu_history_json,
                updated_at_utc = excluded.updated_at_utc,
                residual_history_json = excluded.residual_history_json,
                configuration_json = excluded.configuration_json,
                baseline_quarantine_json = excluded.baseline_quarantine_json,
                last_evaluation_utc = excluded.last_evaluation_utc,
                suspect_residual_history_json =
                    excluded.suspect_residual_history_json
            """,
            (
                detection.context_key,
                json.dumps(context_history),
                timestamp_utc,
                json.dumps(residual_history),
                json.dumps(configuration, sort_keys=True),
                json.dumps(baseline_quarantine),
                last_evaluation,
                json.dumps(suspect_history),
            ),
        )
        if detection.is_anomaly:
            connection.execute(
                """
                INSERT INTO anomaly_observations (
                    timestamp_utc, workload_context_key, actual_cpu_pct,
                    expected_cpu_pct, residual_pct, dynamic_threshold_pct,
                    anomaly_score, severity, explanation
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp_utc,
                    detection.context_key,
                    sample.cpu_utilization_pct,
                    detection.expected_cpu_pct,
                    detection.residual_pct,
                    detection.dynamic_threshold_pct,
                    detection.anomaly_score,
                    detection.severity,
                    detection.explanation,
                ),
            )
            alert_state = connection.execute(
                """
                SELECT active_event_timestamp_utc
                FROM anomaly_alert_state
                WHERE workload_context_key = ?
                """,
                (detection.context_key,),
            ).fetchone()
            active_event = alert_state[0] if alert_state else None
            if active_event is not None:
                connection.execute(
                    """
                    UPDATE anomaly_events
                    SET last_timestamp_utc = ?,
                        sample_count = sample_count + 1,
                        max_anomaly_score = MAX(max_anomaly_score, ?),
                        severity = CASE
                            WHEN severity = 'critical' OR ? = 'critical' THEN 'critical'
                            WHEN severity = 'high' OR ? = 'high' THEN 'high'
                            ELSE severity
                        END
                    WHERE timestamp_utc = ?
                    """,
                    (
                        timestamp_utc,
                        detection.anomaly_score,
                        detection.severity,
                        detection.severity,
                        active_event,
                    ),
                )
                alert_timestamp = active_event
            else:
                connection.execute(
                    """
                    INSERT INTO anomaly_events (
                        timestamp_utc, host_label, source_label, actual_cpu_pct,
                        expected_cpu_pct, dynamic_threshold_pct, anomaly_score,
                        severity, explanation, workload_context_key,
                        last_timestamp_utc, sample_count, max_anomaly_score
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        timestamp_utc,
                        "NSE_SIM-synthetic-host",
                        sample.source_label,
                        sample.cpu_utilization_pct,
                        detection.expected_cpu_pct,
                        detection.dynamic_threshold_pct,
                        detection.anomaly_score,
                        detection.severity,
                        detection.explanation,
                        detection.context_key,
                        timestamp_utc,
                        detection.anomaly_score,
                    ),
                )
                alert_timestamp = timestamp_utc
            connection.execute(
                """
                INSERT INTO anomaly_alert_state (
                    workload_context_key, active_event_timestamp_utc,
                    normal_samples_since_alert
                ) VALUES (?, ?, 0)
                ON CONFLICT(workload_context_key) DO UPDATE SET
                    active_event_timestamp_utc = excluded.active_event_timestamp_utc,
                    normal_samples_since_alert = 0
                """,
                (detection.context_key, alert_timestamp),
            )
        else:
            alert_state = connection.execute(
                """
                SELECT active_event_timestamp_utc, normal_samples_since_alert
                FROM anomaly_alert_state
                WHERE workload_context_key = ?
                """,
                (detection.context_key,),
            ).fetchone()
            if alert_state and alert_state[0] is not None:
                normal_samples = alert_state[1] + 1
                if normal_samples >= ALERT_RECOVERY_SAMPLES:
                    connection.execute(
                        """
                        UPDATE anomaly_events
                        SET closed_at_utc = ?
                        WHERE timestamp_utc = ?
                        """,
                        (timestamp_utc, alert_state[0]),
                    )
                    connection.execute(
                        """
                        UPDATE anomaly_alert_state
                        SET active_event_timestamp_utc = NULL,
                            normal_samples_since_alert = 0
                        WHERE workload_context_key = ?
                        """,
                        (detection.context_key,),
                    )
                else:
                    connection.execute(
                        """
                        UPDATE anomaly_alert_state
                        SET normal_samples_since_alert = ?
                        WHERE workload_context_key = ?
                        """,
                        (normal_samples, detection.context_key),
                    )
    return True


def save_sample(database_path: str | Path, sample: TelemetrySample) -> None:
    with sqlite_write_connection(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc,
                source_label,
                cpu_utilization_pct,
                ram_utilization_pct,
                transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                sample.timestamp.isoformat(),
                sample.source_label,
                sample.cpu_utilization_pct,
                sample.ram_utilization_pct,
                sample.transaction_throughput_tps,
                json.dumps(sample.workload_context, sort_keys=True),
            ),
        )
