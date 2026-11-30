from telemetry.phase11_17_evaluation import _metric_counts


def test_bucket_metric_counts_and_rates_are_independently_reproducible() -> None:
    rows = [
        {"actual": "ANOMALY", "predicted": "HIGH_ANOMALY"},
        {"actual": "ANOMALY", "predicted": "NORMAL"},
        {"actual": "NORMAL", "predicted": "LOW_ANOMALY"},
        {"actual": "NORMAL", "predicted": "NORMAL"},
    ]
    result = _metric_counts(rows, "predicted", "actual")
    assert (
        result["true_positives"],
        result["false_positives"],
        result["true_negatives"],
        result["false_negatives"],
    ) == (1, 1, 1, 1)
    assert result["precision"] == 0.5
    assert result["recall"] == 0.5
    assert result["f1"] == 0.5
    assert result["false_positive_rate"] == 0.5
    assert result["confusion_matrix"]["rows_actual_anomaly_normal"] == [
        [1, 1],
        [1, 1],
    ]


def test_zero_denominators_are_safe() -> None:
    result = _metric_counts(
        [{"actual": "NORMAL", "predicted": "NORMAL"}],
        "predicted",
        "actual",
    )
    assert result["precision"] == 0
    assert result["recall"] == 0
    assert result["f1"] == 0
    assert result["false_positive_rate"] == 0
