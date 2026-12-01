import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

import pytest
from fastapi.testclient import TestClient

from telemetry.api import create_app
from telemetry.storage import initialize_database


UTC = timezone.utc
AS_OF = datetime(2026, 10, 29, 6, 40, tzinfo=UTC)


def _write_reference_samples(path, samples) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as dataset_file:
        writer = csv.DictWriter(
            dataset_file,
            fieldnames=(
                "timestamp_utc",
                "source_label",
                "cpu_utilization_pct",
                "ram_utilization_pct",
                "transaction_throughput_tps",
                "workload_context_json",
            ),
        )
        writer.writeheader()
        for timestamp, cpu, ram, throughput in samples:
            writer.writerow(
                {
                    "timestamp_utc": timestamp.isoformat(),
                    "source_label": "NSE_SIM",
                    "cpu_utilization_pct": cpu,
                    "ram_utilization_pct": ram,
                    "transaction_throughput_tps": throughput,
                    "workload_context_json": json.dumps(
                        {"anomaly_injected": False}
                    ),
                }
            )


def _history_client(tmp_path, samples, *, as_of=AS_OF):
    database_path = tmp_path / "telemetry.db"
    initialize_database(database_path)
    dataset_path = tmp_path / "reference" / "samples.csv"
    _write_reference_samples(dataset_path, samples)
    app = create_app(
        database_path,
        reference_dataset_path=dataset_path,
        history_clock=lambda: as_of,
    )
    return TestClient(app), dataset_path, database_path


def test_history_windows_use_inclusive_start_exclusive_end_and_known_means(
    tmp_path,
) -> None:
    samples = [
        (AS_OF - timedelta(days=30, seconds=1), 5, 5, 5),
        (AS_OF - timedelta(days=30), 10, 20, 100),
        (AS_OF - timedelta(days=15), 40, 50, 300),
        (AS_OF - timedelta(days=7), 60, 70, 500),
        (AS_OF - timedelta(seconds=1), 90, 90, 900),
        (AS_OF, 100, 100, 1000),
    ]
    client, _, _ = _history_client(tmp_path, samples)

    with client:
        responses = {
            days: client.get("/api/history", params={"days": days})
            for days in (7, 15, 30)
        }

    expected = {
        7: (2, 75.0, 80.0, 700.0),
        15: (3, 190 / 3, 70.0, 1700 / 3),
        30: (4, 50.0, 57.5, 450.0),
    }
    for days, response in responses.items():
        assert response.status_code == 200
        result = response.json()
        count, cpu, ram, throughput = expected[days]
        assert result["days"] == days
        assert result["requested_start_utc"] == (
            AS_OF - timedelta(days=days)
        ).isoformat()
        assert result["as_of_utc"] == AS_OF.isoformat()
        assert result["coverage"]["sample_count"] == count
        assert result["means"] == {
            "cpu": pytest.approx(cpu),
            "ram": pytest.approx(ram),
            "throughput": pytest.approx(throughput),
        }
        assert result["status"] == "partial"
        assert result["coverage"]["complete"] is False
        assert result["synthetic_label"] == "NSE_SIM"

    seven_day_series = responses[7].json()["daily_series"]
    assert sum(point["sample_count"] for point in seven_day_series) == 2
    assert [point["cpu_mean_pct"] for point in seven_day_series] == [60, 90]


@pytest.mark.parametrize("days", [6, 8, 14, 31, 0, "invalid"])
def test_history_rejects_unsupported_windows(tmp_path, days) -> None:
    client, _, _ = _history_client(tmp_path, [])

    with client:
        response = client.get("/api/history", params={"days": days})

    assert response.status_code == 422


def test_empty_historical_source_returns_empty_coverage_and_null_means(tmp_path) -> None:
    client, _, _ = _history_client(tmp_path, [])

    with client:
        response = client.get("/api/history", params={"days": 30})

    assert response.status_code == 200
    assert response.json()["status"] == "empty"
    assert response.json()["coverage"]["sample_count"] == 0
    assert response.json()["coverage"]["complete"] is False
    assert response.json()["means"] == {
        "cpu": None,
        "ram": None,
        "throughput": None,
    }
    assert response.json()["daily_series"] == []


def test_duplicate_timestamps_are_reported_as_unreadable_history(tmp_path) -> None:
    timestamp = AS_OF - timedelta(hours=1)
    client, _, _ = _history_client(
        tmp_path,
        [
            (timestamp, 25, 30, 400),
            (timestamp, 35, 40, 500),
        ],
    )

    with client:
        response = client.get("/api/history", params={"days": 7})

    assert response.status_code == 503


def test_missing_or_malformed_historical_source_returns_explicit_api_error(
    tmp_path,
) -> None:
    database_path = tmp_path / "telemetry.db"
    initialize_database(database_path)
    missing_dataset = tmp_path / "missing.csv"
    with TestClient(
        create_app(
            database_path,
            reference_dataset_path=missing_dataset,
            history_clock=lambda: AS_OF,
        )
    ) as client:
        missing = client.get("/api/history", params={"days": 7})
    assert missing.status_code == 503

    malformed_dataset = tmp_path / "bad.csv"
    malformed_dataset.write_text(
        "timestamp_utc,source_label,cpu_utilization_pct\ninvalid,NSE_SIM,not-a-number\n",
        encoding="utf-8",
    )
    with TestClient(
        create_app(
            database_path,
            reference_dataset_path=malformed_dataset,
            history_clock=lambda: AS_OF,
        )
    ) as client:
        malformed = client.get("/api/history", params={"days": 7})
    assert malformed.status_code == 503


def test_reference_dataset_proves_seven_day_coverage_without_claiming_30_days(
    tmp_path,
) -> None:
    database_path = tmp_path / "telemetry.db"
    initialize_database(database_path)
    reference_path = (
        Path(__file__).resolve().parents[1]
        / "data"
        / "reference_v1"
        / "samples.csv"
    )
    if not reference_path.is_file():
        pytest.skip(
            f"Required ignored artifact is absent: {reference_path}"
        )
    as_of = datetime(2026, 11, 1, 18, 30, tzinfo=UTC)
    with TestClient(
        create_app(
            database_path,
            reference_dataset_path=reference_path,
            history_clock=lambda: as_of,
        )
    ) as client:
        seven_days = client.get("/api/history", params={"days": 7}).json()
        fifteen_days = client.get("/api/history", params={"days": 15}).json()
        thirty_days = client.get("/api/history", params={"days": 30}).json()

    assert seven_days["coverage"]["complete"] is True
    assert seven_days["coverage"]["sample_count"] == 7 * 24 * 60
    assert fifteen_days["coverage"]["complete"] is False
    assert thirty_days["coverage"]["complete"] is False
    assert thirty_days["coverage"]["sample_count"] == 14 * 24 * 60
    assert fifteen_days["coverage"]["sample_count"] == 14 * 24 * 60


def test_reference_v2_provides_complete_windows_and_excludes_future_samples(
    tmp_path,
) -> None:
    reference_path = (
        Path(__file__).resolve().parents[1]
        / "data"
        / "reference_v2"
        / "samples.csv"
    )
    if not reference_path.is_file():
        pytest.skip(
            f"Required ignored artifact is absent: {reference_path}"
        )
    database_path = tmp_path / "telemetry.db"
    initialize_database(database_path)
    as_of = datetime(2026, 10, 29, 6, 40, 30, tzinfo=UTC)
    with TestClient(
        create_app(database_path, history_clock=lambda: as_of)
    ) as client:
        results = {
            days: client.get("/api/history", params={"days": days}).json()
            for days in (7, 15, 30)
        }

    for days, result in results.items():
        assert result["source"] == "reference_v2 synthetic historical dataset"
        assert result["status"] == "complete"
        assert result["coverage"]["complete"] is True
        assert result["coverage"]["sample_count"] == days * 24 * 60
        assert result["coverage"]["coverage_pct"] == 100
        assert result["requested_start_utc"] == (
            as_of - timedelta(days=days)
        ).isoformat()
        assert datetime.fromisoformat(
            result["coverage"]["last_sample_utc"]
        ) < as_of
        assert result["units"] == {
            "cpu_mean": "%",
            "ram_mean": "%",
            "throughput_mean": "transactions/second",
        }
        assert sum(
            point["sample_count"] for point in result["daily_series"]
        ) == days * 24 * 60


def test_historical_means_remain_separate_from_live_telemetry(tmp_path) -> None:
    live_sample = (AS_OF - timedelta(seconds=1), 99, 98, 9999)
    history_sample = (AS_OF - timedelta(days=1), 20, 30, 400)
    client, _, database_path = _history_client(tmp_path, [history_sample])
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO telemetry_samples (
                timestamp_utc, source_label, cpu_utilization_pct,
                ram_utilization_pct, transaction_throughput_tps,
                workload_context_json
            ) VALUES (?, 'NSE_SIM', ?, ?, ?, '{}')
            """,
            (
                live_sample[0].isoformat(),
                live_sample[1],
                live_sample[2],
                live_sample[3],
            ),
        )

    with client:
        live = client.get("/api/telemetry").json()["items"][0]
        history = client.get("/api/history", params={"days": 7}).json()

    assert live["cpu_utilization_pct"] == 99
    assert history["means"]["cpu"] == 20
    assert history["means"]["ram"] == 30
    assert history["means"]["throughput"] == 400
    assert history["source"] != "live telemetry"
