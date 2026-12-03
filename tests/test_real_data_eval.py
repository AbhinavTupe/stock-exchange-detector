import json
from datetime import datetime, timedelta, timezone

from telemetry.real_data_eval import (
    LabelWindow,
    NabSeries,
    Setting,
    _setting_alarms,
    evaluate_series,
    load_nab_series,
)


def test_nab_loader_forward_fills_one_second_and_reads_window_labels(tmp_path) -> None:
    csv_path = tmp_path / "cpu.csv"
    csv_path.write_text(
        "timestamp,value\n"
        "2014-01-01 00:00:00,10\n"
        "2014-01-01 00:00:03,12.5\n",
        encoding="utf-8",
    )
    windows_path = tmp_path / "windows.json"
    windows_path.write_text(
        json.dumps(
            {
                "realAWSCloudwatch/cpu.csv": [
                    ["2014-01-01 00:00:01.000000", "2014-01-01 00:00:02.000000"]
                ]
            }
        ),
        encoding="utf-8",
    )

    series = load_nab_series(
        csv_path,
        windows_path,
        "realAWSCloudwatch/cpu.csv",
    )

    assert series.values == (10.0, 10.0, 10.0, 12.5)
    assert series.source_sample_count == 2
    assert series.source_cadence_seconds == 3.0
    assert series.anomaly_windows == (
        LabelWindow(
            datetime(2014, 1, 1, 0, 0, 1, tzinfo=timezone.utc),
            datetime(2014, 1, 1, 0, 0, 2, tzinfo=timezone.utc),
        ),
    )


def test_evaluator_maps_source_series_to_cpu_without_other_metrics() -> None:
    start = datetime(2014, 1, 1, tzinfo=timezone.utc)
    series = NabSeries(
        series_key="realAWSCloudwatch/cpu.csv",
        timestamps=tuple(start + timedelta(seconds=index) for index in range(7200)),
        values=(10.0,) * 7200,
        anomaly_windows=(),
        source_sample_count=7200,
        source_cadence_seconds=1.0,
    )

    result = evaluate_series(
        series,
        {"scenario_selected": Setting(3.0, 30, 5)},
    )

    assert result["mapped_metric"] == "cpu"
    assert set(result["settings"]) == {"scenario_selected"}
    assert result["settings"]["scenario_selected"]["normal_exposure_hours"] > 0


def test_frozen_settings_detect_a_sustained_cpu_shift() -> None:
    references = [[10.0] * 900 for _ in range(7)]
    target = [10.0] * 900
    target[300:360] = [20.0] * 60
    reference_prefixes = []
    for reference in references:
        prefix = [0.0]
        for value in reference:
            prefix.append(prefix[-1] + value)
        reference_prefixes.append(prefix)

    alarms = _setting_alarms(
        target,
        reference_prefixes,
        [10.0] * 900,
        [1.0] * 900,
        Setting(3.0, 30, 5),
    )

    assert any(alarms)
