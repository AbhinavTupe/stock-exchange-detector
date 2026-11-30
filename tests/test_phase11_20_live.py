from telemetry.phase11_18_detector import score_rolling_minutes


def test_phase11_18_scores_a_live_sixty_second_window() -> None:
    references = [[50.0] * 60 for _ in range(7)]
    target = [50.0] * 60
    target[15:45] = [100.0] * 30

    result = score_rolling_minutes(
        target, references, threshold=4.0, scale_floor=1.0
    )

    assert len(result) == 1
    assert result[0]["status"] == "HIGH_ANOMALY"
    assert result[0]["threshold"] == 4.0
    assert result[0]["longest_abnormal_run_seconds"] == 30
