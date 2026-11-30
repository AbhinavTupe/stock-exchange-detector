from datetime import datetime, timezone
import random
import sqlite3

from telemetry import demo_replay
from telemetry.config import load_config
from telemetry.storage import initialize_simulation_database


def test_replay_samples_use_worker_processing_path(tmp_path, monkeypatch):
    database_path = tmp_path / "replay.db"
    initialize_simulation_database(database_path, 60)
    config = load_config()
    detector = demo_replay._worker_detector(database_path, config)
    calls = 0
    original_process_sample = demo_replay.process_sample

    def counted_process_sample(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original_process_sample(*args, **kwargs)

    monkeypatch.setattr(demo_replay, "process_sample", counted_process_sample)
    start = datetime(2026, 10, 26, 0, 0, tzinfo=timezone.utc)
    processed = demo_replay._replay_samples(
        database_path,
        detector,
        config,
        start_utc=start,
        end_utc=start.replace(second=2),
        rng=random.Random(1),
        simulation_speed=60,
    )

    with sqlite3.connect(database_path) as connection:
        persisted = connection.execute(
            "SELECT COUNT(*) FROM telemetry_samples"
        ).fetchone()[0]

    assert processed == 2
    assert calls == 2
    assert persisted == 2


def test_prepare_demo_database_executes_summary_path(tmp_path, monkeypatch):
    database_path = tmp_path / "prepared.db"
    monkeypatch.setattr(
        demo_replay,
        "_replay_samples",
        lambda *args, **kwargs: 0,
    )
    monkeypatch.setattr(
        demo_replay,
        "process_completed_bucket_windows",
        lambda *args, **kwargs: 0,
    )

    report = demo_replay.prepare_demo_database(
        database_path,
        start=datetime(2026, 10, 26, tzinfo=timezone.utc),
        days=1,
        seed=1,
    )

    assert report["sample_count"] == 0
    assert report["finalized_bucket_count"] == 0
    assert report["persisted_bucket_count"] == 0
