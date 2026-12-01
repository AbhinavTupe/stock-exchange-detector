from pathlib import Path

import pytest


def pytest_collection_modifyitems(config, items) -> None:
    baseline_path = Path(config.rootpath) / "data" / "phase11_15_history.sqlite3"
    if baseline_path.is_file():
        return

    protected_test = (
        "test_phase11_16_evaluation.py::"
        "test_evaluation_uses_six_labelled_buckets_and_separate_clean_history"
    )
    for item in items:
        if item.nodeid.endswith(protected_test):
            item.add_marker(
                pytest.mark.skip(
                    reason=f"Required ignored artifact is absent: {baseline_path}"
                )
            )
