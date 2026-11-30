import pytest

from telemetry.phase11_18_detector import score_rolling_minute, score_rolling_minutes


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
