from telemetry.evaluation_15m import run_controlled_evaluation


def test_controlled_15m_evaluation_reports_measured_classification_and_delay():
    report = run_controlled_evaluation()

    metrics = report["classification_metrics"]
    assert metrics == {
        "eligible_windows": 9,
        "excluded_windows": 3,
        "true_positives": 3,
        "false_positives": 0,
        "true_negatives": 6,
        "false_negatives": 0,
        "precision": 1.0,
        "recall": 1.0,
        "f1_score": 1.0,
        "mean_detection_delay_seconds": 700.0,
        "detection_delay_seconds": [600.0, 900.0, 600.0],
    }
    results = {item["scenario"]: item for item in report["scenarios"]}
    assert results["normal_closing"]["status"] == "NORMAL"
    assert results["reference_contaminated"]["status"] == "NORMAL"
    assert results["reference_contaminated"]["reference_contaminated"] is True
    assert results["sudden_cpu_spike"]["status"] == "ANOMALOUS"
    assert results["sustained_cpu_increase"]["status"] == "ANOMALOUS"
    assert results["short_spike_hidden_by_average"]["status"] == "ANOMALOUS"
    assert results["opening_to_midday_transition"]["status"] == "SESSION_MIXED"
    assert results["incomplete_target"]["status"] == "INSUFFICIENT_DATA"
    assert results["insufficient_reference"]["status"] == "INSUFFICIENT_REFERENCE"
