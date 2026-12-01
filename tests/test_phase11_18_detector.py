import sqlite3
import json
from datetime import datetime, timedelta, timezone

import pytest

from telemetry.phase11_18_detector import (
    BUCKET_SECONDS,
    CONFIG_PATH,
    DEFAULT_BASELINE_CUTOFF_DATE,
    MINUTE_SECONDS,
    PHASE11_18_CONFIG,
    ROLLING_STRIDE_SECONDS,
    _clean_references,
    _time_aware_references,
    calculate_workload_adjustment,
    load_phase11_18_config,
    score_rolling_minute,
    score_rolling_minutes,
)
from telemetry.phase11_18_live import (
    _baseline_references,
    initialize_live_store,
    live_database_path,
    read_live_results,
    process_phase11_18_live_sample,
)
from telemetry.storage import initialize_database


def test_rolling_minute_detects_sustained_shift_and_preserves_window_time() -> None:
    references = [[50.0] * 900 for _ in range(7)]
    target = [50.0] * 900
    target[300:360] = [56.0] * 60

    result = score_rolling_minute(target, references, threshold=4.0)

    assert result["status"] == "HIGH_ANOMALY"
    assert result["window_offset_seconds"] <= 300
    assert result["longest_abnormal_run_seconds"] >= 10
    assert result["persistence_required_seconds"] == 10
    assert len(score_rolling_minutes(target, references)) == 57


def test_rolling_minute_rejects_short_run_and_requires_clean_history() -> None:
    references = [[50.0] * 900 for _ in range(7)]
    target = [50.0] * 900
    target[300:305] = [100.0] * 5

    result = score_rolling_minute(target, references, threshold=4.0)

    assert result["status"] == "NORMAL"
    with pytest.raises(ValueError, match="seven"):
        score_rolling_minute(target, references[:6])


def test_baseline_cutoff_is_validated_and_parameterized() -> None:
    class EmptyResult:
        def fetchall(self):
            return []

    class RecordingConnection:
        query = ""
        parameters = ()

        def execute(self, query, parameters=()):
            self.query = query
            self.parameters = parameters
            return EmptyResult()

    connection = RecordingConnection()
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _clean_references(connection, "opening", "09:15", cutoff_date="2026-2-3")

    with pytest.raises(ValueError, match="Only"):
        _clean_references(
            connection,
            "opening",
            "09:15",
            cutoff_date="2026-11-07",
        )

    assert "trading_date < ?" in connection.query
    assert "2026-11-07" not in connection.query
    assert connection.parameters[:4] == (
        "historical_synthetic", "2026-11-07", "opening", "09:15"
    )
    assert connection.parameters[-1] == 7
    assert DEFAULT_BASELINE_CUTOFF_DATE == "2026-11-06"


def test_versioned_config_matches_pre_refactor_detector_constants() -> None:
    config = load_phase11_18_config()

    assert config == PHASE11_18_CONFIG
    assert config.version == "phase11.18-baseline-v1"
    assert config.adaptive_version == "phase11.18-adaptive-v1"
    assert config.sampling_interval_seconds == 1
    assert config.bucket_seconds == BUCKET_SECONDS == 900
    assert config.window_seconds == MINUTE_SECONDS == 60
    assert config.cadence_seconds == ROLLING_STRIDE_SECONDS == 15
    assert config.evaluation_score_threshold == 3.5
    assert config.live_score_threshold == 4.0
    assert config.per_sample_threshold == 2.5
    assert config.persistence_seconds == 10
    assert config.reference_count == 7
    assert config.scale_floors == {"cpu": 1.0, "ram": 1.0, "tps": 150.0}
    assert config.baseline_cutoff_date == DEFAULT_BASELINE_CUTOFF_DATE
    assert config.weekday_matching_enabled is False
    assert config.workload_adjustment_enabled is False
    assert config.workload_adjustment_gain == 0.25


def test_config_loader_rejects_invalid_values(tmp_path) -> None:
    source = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    source["reference_count"] = 0
    path = tmp_path / "invalid-config.json"
    path.write_text(json.dumps(source), encoding="utf-8")

    with pytest.raises(ValueError, match="positive integers"):
        load_phase11_18_config(path)


def _reference_database(days, contaminated=()) -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE telemetry_buckets_15m (
            bucket_start_utc TEXT, bucket_end_utc TEXT, trading_date TEXT,
            session_phase TEXT, slot_start_local TEXT, data_origin TEXT,
            is_complete INTEGER, is_contaminated INTEGER, is_trading_day INTEGER,
            confirmed_anomalous INTEGER, structural_invalid_count INTEGER,
            duplicate_second_count INTEGER, injected_sample_count INTEGER,
            unique_second_count INTEGER, coverage_pct REAL
        );
        CREATE TABLE telemetry_samples (
            timestamp_utc TEXT, cpu_utilization_pct REAL,
            ram_utilization_pct REAL, transaction_throughput_tps REAL
        );
        """
    )
    for index, day in enumerate(days):
        start = datetime.fromisoformat(f"{day}T03:45:00+00:00")
        end = start + timedelta(seconds=900)
        connection.execute(
            """
            INSERT INTO telemetry_buckets_15m VALUES
            (?,? ,?,'opening','09:15','historical_synthetic',1,?,1,0,0,0,0,900,100)
            """,
            (
                start.isoformat(), end.isoformat(), day,
                int(day in contaminated),
            ),
        )
        connection.executemany(
            """
            INSERT INTO telemetry_samples VALUES (?,?,?,?)
            """,
            [
                (
                    (start + timedelta(seconds=second)).isoformat(),
                    30.0 + index,
                    50.0 + index,
                    1000.0 + index,
                )
                for second in range(900)
            ],
        )
    connection.commit()
    return connection


def test_time_aware_references_are_past_weekday_and_clean() -> None:
    days = [
        "2026-11-19", "2026-11-12", "2026-11-05", "2026-10-29",
        "2026-10-22", "2026-10-15", "2026-10-08", "2026-10-01",
        "2026-09-24", "2026-09-17", "2026-11-11",
    ]
    connection = _reference_database(days, contaminated=("2026-10-22",))
    try:
        selected = _time_aware_references(
            connection,
            "opening",
            "09:15",
            evaluated_date="2026-11-12",
            cutoff_date="2026-11-30",
        )
    finally:
        connection.close()

    assert selected["ready"] is True
    assert selected["fallback"] is None
    assert selected["reference_dates"] == [
        "2026-11-05", "2026-10-29", "2026-10-15", "2026-10-08",
        "2026-10-01", "2026-09-24", "2026-09-17",
    ]
    assert all(date < "2026-11-12" for date in selected["reference_dates"])
    assert all(
        datetime.fromisoformat(day).weekday() == 3
        for day in selected["reference_dates"]
    )


def test_time_aware_fallback_is_explicit_and_insufficient_history_stays_unready() -> None:
    fallback_days = [
        "2026-11-05", "2026-10-29", "2026-11-11", "2026-11-10",
        "2026-11-09", "2026-11-06", "2026-11-04",
    ]
    connection = _reference_database(fallback_days)
    try:
        selected = _time_aware_references(
            connection,
            "opening",
            "09:15",
            evaluated_date="2026-11-12",
            cutoff_date="2026-11-30",
        )
    finally:
        connection.close()
    assert selected["ready"] is True
    assert selected["fallback"] == "current_matching"
    assert len(selected["reference_dates"]) == 7

    short_connection = _reference_database(fallback_days[:5])
    try:
        insufficient = _time_aware_references(
            short_connection,
            "opening",
            "09:15",
            evaluated_date="2026-11-12",
            cutoff_date="2026-11-30",
        )
    finally:
        short_connection.close()
    assert insufficient["ready"] is False
    assert insufficient["fallback"] == "current_matching"
    assert len(insufficient["reference_dates"]) == 5


def test_workload_adjustment_is_bounded_and_freezes_suspect_or_short_history() -> None:
    centers = [50.0] * 300
    scales = [2.0] * 300
    result = calculate_workload_adjustment(
        "cpu",
        expected=50.0,
        robust_scale=2.0,
        previous_values=[50.8] * 300,
        previous_reference_centers=centers,
        previous_reference_scales=scales,
        gain=1.0,
    )
    assert result["expected_adjustment"] == pytest.approx(0.8)
    assert result["expected_after_adjustment"] == pytest.approx(50.8)

    spike_filtered = calculate_workload_adjustment(
        "cpu",
        expected=50.0,
        robust_scale=2.0,
        previous_values=[50.0] * 295 + [100.0] * 5,
        previous_reference_centers=centers,
        previous_reference_scales=[1.0] * 300,
        gain=1.0,
    )
    assert spike_filtered["expected_adjustment"] == 0.0
    assert spike_filtered["reason"] == "no_recent_shift"

    frozen = calculate_workload_adjustment(
        "cpu",
        expected=50.0,
        robust_scale=2.0,
        previous_values=[53.0] * 300,
        previous_reference_centers=centers,
        previous_reference_scales=scales,
        gain=1.0,
    )
    assert frozen["expected_adjustment"] == 0.0
    assert frozen["reason"] == "suspect_history_frozen"

    short = calculate_workload_adjustment(
        "cpu",
        expected=50.0,
        robust_scale=2.0,
        previous_values=[50.8] * 299 + [float("nan")],
        previous_reference_centers=centers,
        previous_reference_scales=scales,
        gain=1.0,
    )
    assert short["expected_adjustment"] == 0.0
    assert short["reason"] == "warm_up_or_invalid_history"


def test_workload_adjustment_tracks_legitimate_shift_but_freezes_sustained_anomaly() -> None:
    centers = [50.0] * 300
    scales = [2.0] * 300

    legitimate = calculate_workload_adjustment(
        "cpu",
        expected=50.0,
        robust_scale=2.0,
        previous_values=[50.8] * 300,
        previous_reference_centers=centers,
        previous_reference_scales=scales,
        gain=PHASE11_18_CONFIG.workload_adjustment_gain,
    )
    assert legitimate["reason"] == "recent_workload_adjusted"
    assert legitimate["expected_before_adjustment"] == 50.0
    assert legitimate["expected_after_adjustment"] == pytest.approx(50.2)

    sustained_anomaly = calculate_workload_adjustment(
        "cpu",
        expected=50.0,
        robust_scale=2.0,
        previous_values=[53.0] * 300,
        previous_reference_centers=centers,
        previous_reference_scales=scales,
        gain=PHASE11_18_CONFIG.workload_adjustment_gain,
    )
    assert sustained_anomaly["reason"] == "suspect_history_frozen"
    assert sustained_anomaly["expected_adjustment"] == 0.0
    assert sustained_anomaly["expected_after_adjustment"] == 50.0


@pytest.mark.parametrize(
    ("name", "target", "expected"),
    [
        (
            "flat",
            [50.0] * 900,
            (0, 50.0, 50.0, 1.0, 0.0, "HIGH", 0, "NORMAL"),
        ),
        (
            "high",
            [50.0] * 300 + [56.0] * 60 + [50.0] * 540,
            (300, 56.0, 50.0, 1.0, 6.0, "HIGH", 60, "HIGH_ANOMALY"),
        ),
        (
            "low",
            [50.0] * 300 + [44.0] * 60 + [50.0] * 540,
            (300, 44.0, 50.0, 1.0, 6.0, "LOW", 60, "LOW_ANOMALY"),
        ),
        (
            "short-spike",
            [50.0] * 300 + [100.0] * 5 + [50.0] * 595,
            (
                255, 54.166666666666664, 50.0, 1.0,
                4.166666666666664, "HIGH", 5, "NORMAL",
            ),
        ),
    ],
)
def test_fixed_fixture_outputs_match_pre_refactor_capture(name, target, expected) -> None:
    references = [[50.0] * 900 for _ in range(7)]
    result = score_rolling_minute(target, references, threshold=4.0)

    actual = tuple(
        result[key]
        for key in (
            "window_offset_seconds", "target_mean", "expected_mean",
            "robust_scale", "score", "direction",
            "longest_abnormal_run_seconds", "status",
        )
    )
    assert actual[0] == expected[0]
    assert actual[1:5] == pytest.approx(expected[1:5])
    assert actual[5:] == expected[5:]


def test_live_baseline_cache_is_keyed_by_cutoff_date(monkeypatch, tmp_path) -> None:
    calls = []

    def fake_clean_references(connection, phase, slot, *, cutoff_date):
        calls.append(cutoff_date)
        return {"cpu": [[float(len(calls))]]}

    monkeypatch.setattr(
        "telemetry.phase11_18_detector._clean_references",
        fake_clean_references,
    )
    _baseline_references.cache_clear()
    path = str(tmp_path / "baseline.sqlite3")
    sqlite3.connect(path).close()
    try:
        first = _baseline_references(
            path, "opening", "09:15", "2026-11-06"
        )
        second = _baseline_references(
            path, "opening", "09:15", "2026-11-07"
        )
    finally:
        _baseline_references.cache_clear()

    assert calls == ["2026-11-06", "2026-11-07"]
    assert first != second


def test_live_adapter_validates_cutoff_before_skipping_off_cadence_sample() -> None:
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        process_phase11_18_live_sample(
            "unused-live.sqlite3",
            "unused-baseline.sqlite3",
            datetime(2026, 11, 6, tzinfo=timezone.utc),
            baseline_cutoff_date="2026-11-31",
        )


def test_live_adapter_passes_cutoff_to_baseline_loader(monkeypatch, tmp_path) -> None:
    database_path = tmp_path / "live.db"
    initialize_database(database_path)
    evaluation_timestamp = datetime(2026, 11, 6, 3, 50, 15, tzinfo=timezone.utc)
    first_sample = evaluation_timestamp - timedelta(seconds=59)
    with sqlite3.connect(database_path) as connection:
        connection.executemany(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, 'NSE_SIM', 50, 50, 50, '{}')
            """,
            [
                ((first_sample + timedelta(seconds=offset)).isoformat(),)
                for offset in range(60)
            ],
        )
    calls = []

    def fake_baseline_references(path, phase, slot, baseline_cutoff_date):
        calls.append((phase, slot, baseline_cutoff_date))
        return {
            metric: [[50.0] * 900 for _ in range(7)]
            for metric in ("cpu", "ram", "tps")
        }

    monkeypatch.setattr(
        "telemetry.phase11_18_live._baseline_references",
        fake_baseline_references,
    )
    baseline_path = tmp_path / "unused-baseline.sqlite3"
    sqlite3.connect(baseline_path).close()
    monkeypatch.setattr(
        "telemetry.phase11_18_live._current_reference_dates",
        lambda *args, **kwargs: ["2026-10-30"] * 7,
    )

    assert process_phase11_18_live_sample(
        database_path,
        baseline_path,
        evaluation_timestamp,
        baseline_cutoff_date="2026-11-07",
    ) == 3
    assert calls == [("opening", "09:15", "2026-11-07")]
    items = read_live_results(database_path)["items"]
    assert all(
        json.loads(item["reference_dates_json"]) == ["2026-10-30"] * 7
        for item in items
    )


def test_live_weekday_mode_persists_config_references_and_fallback(monkeypatch, tmp_path) -> None:
    database_path = tmp_path / "live-weekday.db"
    initialize_database(database_path)
    evaluation_timestamp = datetime(2026, 11, 6, 3, 50, 15, tzinfo=timezone.utc)
    first_sample = evaluation_timestamp - timedelta(seconds=59)
    with sqlite3.connect(database_path) as connection:
        connection.executemany(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, 'NSE_SIM', 50, 50, 1000, '{}')
            """,
            [
                ((first_sample + timedelta(seconds=offset)).isoformat(),)
                for offset in range(60)
            ],
        )
    baseline_path = tmp_path / "baseline-weekday.sqlite3"
    sqlite3.connect(baseline_path).close()

    calls = []

    def fake_weekday_references(connection, phase, slot, *, evaluated_date, cutoff_date):
        calls.append((phase, slot, evaluated_date, cutoff_date))
        return {
            "references": {
                metric: [[50.0] * 900 for _ in range(7)]
                for metric in ("cpu", "ram", "tps")
            },
            "reference_dates": ["2026-10-30", "2026-10-23"],
            "fallback": "current_matching",
            "ready": False,
        }

    monkeypatch.setattr(
        "telemetry.phase11_18_live._time_aware_references",
        fake_weekday_references,
    )
    assert process_phase11_18_live_sample(
        database_path,
        baseline_path,
        evaluation_timestamp,
        weekday_matching=True,
    ) == 3
    results = read_live_results(database_path)

    assert calls == [("opening", "09:15", "2026-11-06", DEFAULT_BASELINE_CUTOFF_DATE)]
    assert {row["status"] for row in results["items"]} == {"INSUFFICIENT_DATA"}
    assert {row["mode"] for row in results["items"]} == {"weekday"}
    assert {row["config_version"] for row in results["items"]} == {
        f"{PHASE11_18_CONFIG.version}+{PHASE11_18_CONFIG.adaptive_version}"
    }
    assert {row["fallback_reason"] for row in results["items"]} == {
        "current_matching"
    }
    assert all(
        json.loads(row["reference_dates_json"]) == ["2026-10-30", "2026-10-23"]
        for row in results["items"]
    )


def test_live_workload_mode_freezes_adaptation_when_history_has_a_gap(
    monkeypatch, tmp_path
) -> None:
    database_path = tmp_path / "live-workload-gap.db"
    initialize_database(database_path)
    evaluation_timestamp = datetime(2026, 11, 6, 3, 51, 0, tzinfo=timezone.utc)
    slot_start = datetime(2026, 11, 6, 3, 45, 0, tzinfo=timezone.utc)
    rows = []
    for offset in range(361):
        if offset == 10:
            continue
        timestamp = slot_start + timedelta(seconds=offset)
        rows.append((timestamp.isoformat(),))
    with sqlite3.connect(database_path) as connection:
        connection.executemany(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, 'NSE_SIM', 50, 50, 1000, '{}')
            """,
            rows,
        )
    baseline_path = tmp_path / "baseline.sqlite3"
    sqlite3.connect(baseline_path).close()
    monkeypatch.setattr(
        "telemetry.phase11_18_live._baseline_references",
        lambda *args: {
            metric: [[50.0] * 900 for _ in range(7)]
            for metric in ("cpu", "ram", "tps")
        },
    )
    monkeypatch.setattr(
        "telemetry.phase11_18_live._current_reference_dates",
        lambda *args, **kwargs: ["2026-11-05"] * 7,
    )

    assert process_phase11_18_live_sample(
        database_path,
        baseline_path,
        evaluation_timestamp,
        workload_adjustment=True,
    ) == 3
    items = read_live_results(database_path)["items"]

    assert {row["mode"] for row in items} == {"workload"}
    assert {row["adjustment_explanation"] for row in items} == {
        "warm_up_or_invalid_history"
    }
    assert all(
        row["expected_before_adjustment"] == row["expected_after_adjustment"]
        for row in items
    )


def test_existing_live_sidecar_gets_additive_metadata_columns(tmp_path) -> None:
    database_path = tmp_path / "existing-live.db"
    sidecar_path = live_database_path(database_path)
    with sqlite3.connect(sidecar_path) as connection:
        connection.execute(
            """
            CREATE TABLE phase11_18_live_decisions (
                evaluation_timestamp_utc TEXT NOT NULL,
                metric TEXT NOT NULL,
                injection_id TEXT
            )
            """
        )

    assert initialize_live_store(database_path) == sidecar_path
    with sqlite3.connect(sidecar_path) as connection:
        columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(phase11_18_live_decisions)"
            )
        }

    assert {
        "mode", "config_version", "reference_dates_json", "fallback_reason",
        "expected_before_adjustment", "expected_after_adjustment",
        "adjustment_explanation",
    }.issubset(columns)
    assert {"evaluation_timestamp_utc", "metric", "injection_id"}.issubset(columns)
