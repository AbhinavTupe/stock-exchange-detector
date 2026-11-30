import json
from pathlib import Path

from telemetry.phase11_16_evaluation import _metrics, run_evaluation


def test_bucket_metrics_handle_zero_denominators() -> None:
    assert _metrics(0, 0, 4, 0) == {
        "true_positives": 0,
        "false_positives": 0,
        "true_negatives": 4,
        "false_negatives": 0,
        "precision": 0.0,
        "recall": 0.0,
        "f1": 0.0,
        "confusion_matrix": {
            "labels": ["ANOMALY", "NORMAL"],
            "rows_actual_anomaly_normal": [[0, 0], [0, 4]],
        },
    }


def test_evaluation_uses_six_labelled_buckets_and_separate_clean_history(
    tmp_path,
) -> None:
    baseline = Path(__file__).resolve().parents[1] / "data" / "phase11_15_history.sqlite3"
    output = tmp_path / "comparison.json"
    result = run_evaluation(
        tmp_path / "evaluation.sqlite3",
        baseline,
        output,
    )
    assert result["sample_count"] == 5400
    assert result["test_bucket_count"] == 6
    assert result["training_test_leakage"] is False
    assert len(result["decisions"]) == 18
    assert result["sqlite_integrity"] == "ok"
    assert json.loads(output.read_text(encoding="utf-8")) == result
