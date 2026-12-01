# Phase 11.18 Scenario Evaluation

Protocol: `phase11_18_scenario_grid_20261201`. Synthetic scenarios only.

## Frozen selection

| Run | Threshold | Window (s) | Persistence (s) | TP | FN | FP episodes | Precision | Recall | F1 | False alarms/hour |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Selected | 3.0 | 30 | 5 | 35 | 25 | 0 | 1.000 | 0.583 | 0.737 | 0.000 |
| Current | 4.0 | 60 | 10 | 21 | 39 | 0 | 1.000 | 0.350 | 0.519 | 0.000 |

## Validation ranking

| Setting | F1 | FP episodes | False alarms/hour | Mean delay (s) |
|---|---:|---:|---:|---:|
| 3.0 / 30 / 5 | 0.776 | 0 | 0.000 | 51.31578947368421 |
| 3.0 / 30 / 10 | 0.776 | 0 | 0.000 | 52.5 |
| 3.5 / 30 / 5 | 0.710 | 0 | 0.000 | 55.0 |
| 3.5 / 30 / 10 | 0.710 | 0 | 0.000 | 55.0 |
| 3.0 / 30 / 20 | 0.696 | 0 | 0.000 | 67.03125 |
| 4.0 / 60 / 10 | 0.571 | 0 | 0.000 | 65.0 |

## Test results by scenario and metric

| Run | Scenario | Metric | Events | TP | FN | FP episodes | Mean delay (s) |
|---|---|---|---:|---:|---:|---:|---:|
| selected | gradual_drift_high | cpu | 2 | 1 | 1 | 0 | 60.0 |
| selected | gradual_drift_high | ram | 2 | 1 | 1 | 0 | 120.0 |
| selected | gradual_drift_high | tps | 2 | 1 | 1 | 0 | 75.0 |
| selected | gradual_drift_low | cpu | 2 | 1 | 1 | 0 | 135.0 |
| selected | gradual_drift_low | ram | 2 | 2 | 0 | 0 | 157.5 |
| selected | gradual_drift_low | tps | 2 | 1 | 1 | 0 | 120.0 |
| selected | multi_metric | cpu | 6 | 4 | 2 | 0 | 18.75 |
| selected | multi_metric | ram | 6 | 6 | 0 | 0 | 37.5 |
| selected | multi_metric | tps | 6 | 4 | 2 | 0 | 26.25 |
| selected | near_boundary | cpu | 2 | 1 | 1 | 0 | 15.0 |
| selected | near_boundary | ram | 2 | 1 | 1 | 0 | 15.0 |
| selected | near_boundary | tps | 2 | 1 | 1 | 0 | 15.0 |
| selected | short_burst | cpu | 2 | 2 | 0 | 0 | 15.0 |
| selected | short_burst | ram | 2 | 1 | 1 | 0 | 15.0 |
| selected | short_burst | tps | 2 | 1 | 1 | 0 | 15.0 |
| selected | spike | cpu | 2 | 0 | 2 | 0 | n/a |
| selected | spike | ram | 2 | 0 | 2 | 0 | n/a |
| selected | spike | tps | 2 | 0 | 2 | 0 | n/a |
| selected | sustained_high | cpu | 2 | 1 | 1 | 0 | 15.0 |
| selected | sustained_high | ram | 2 | 1 | 1 | 0 | 15.0 |
| selected | sustained_high | tps | 2 | 1 | 1 | 0 | 15.0 |
| selected | sustained_low | cpu | 2 | 1 | 1 | 0 | 15.0 |
| selected | sustained_low | ram | 2 | 1 | 1 | 0 | 15.0 |
| selected | sustained_low | tps | 2 | 2 | 0 | 0 | 22.5 |
| current | gradual_drift_high | cpu | 2 | 1 | 1 | 0 | 105.0 |
| current | gradual_drift_high | ram | 2 | 1 | 1 | 0 | 165.0 |
| current | gradual_drift_high | tps | 2 | 1 | 1 | 0 | 120.0 |
| current | gradual_drift_low | cpu | 2 | 1 | 1 | 0 | 180.0 |
| current | gradual_drift_low | ram | 2 | 1 | 1 | 0 | 120.0 |
| current | gradual_drift_low | tps | 2 | 1 | 1 | 0 | 165.0 |
| current | multi_metric | cpu | 6 | 3 | 3 | 0 | 25.0 |
| current | multi_metric | ram | 6 | 3 | 3 | 0 | 40.0 |
| current | multi_metric | tps | 6 | 3 | 3 | 0 | 30.0 |
| current | near_boundary | cpu | 2 | 0 | 2 | 0 | n/a |
| current | near_boundary | ram | 2 | 0 | 2 | 0 | n/a |
| current | near_boundary | tps | 2 | 0 | 2 | 0 | n/a |
| current | short_burst | cpu | 2 | 0 | 2 | 0 | n/a |
| current | short_burst | ram | 2 | 0 | 2 | 0 | n/a |
| current | short_burst | tps | 2 | 0 | 2 | 0 | n/a |
| current | spike | cpu | 2 | 0 | 2 | 0 | n/a |
| current | spike | ram | 2 | 0 | 2 | 0 | n/a |
| current | spike | tps | 2 | 0 | 2 | 0 | n/a |
| current | sustained_high | cpu | 2 | 1 | 1 | 0 | 30.0 |
| current | sustained_high | ram | 2 | 1 | 1 | 0 | 45.0 |
| current | sustained_high | tps | 2 | 1 | 1 | 0 | 30.0 |
| current | sustained_low | cpu | 2 | 1 | 1 | 0 | 45.0 |
| current | sustained_low | ram | 2 | 1 | 1 | 0 | 30.0 |
| current | sustained_low | tps | 2 | 1 | 1 | 0 | 30.0 |

## Test normal cases

| Run | Normal scenario | Metric | FP episodes | False alarms/hour |
|---|---|---|---:|---:|
| selected | brief_harmless_spike | cpu | 0 | 0.000 |
| selected | brief_harmless_spike | ram | 0 | 0.000 |
| selected | brief_harmless_spike | tps | 0 | 0.000 |
| selected | expected_session_close_load_change | cpu | 0 | 0.000 |
| selected | expected_session_close_load_change | ram | 0 | 0.000 |
| selected | expected_session_close_load_change | tps | 0 | 0.000 |
| selected | expected_session_open_load_change | cpu | 0 | 0.000 |
| selected | expected_session_open_load_change | ram | 0 | 0.000 |
| selected | expected_session_open_load_change | tps | 0 | 0.000 |
| selected | normal_noise | cpu | 0 | 0.000 |
| selected | normal_noise | ram | 0 | 0.000 |
| selected | normal_noise | tps | 0 | 0.000 |
| current | brief_harmless_spike | cpu | 0 | 0.000 |
| current | brief_harmless_spike | ram | 0 | 0.000 |
| current | brief_harmless_spike | tps | 0 | 0.000 |
| current | expected_session_close_load_change | cpu | 0 | 0.000 |
| current | expected_session_close_load_change | ram | 0 | 0.000 |
| current | expected_session_close_load_change | tps | 0 | 0.000 |
| current | expected_session_open_load_change | cpu | 0 | 0.000 |
| current | expected_session_open_load_change | ram | 0 | 0.000 |
| current | expected_session_open_load_change | tps | 0 | 0.000 |
| current | normal_noise | cpu | 0 | 0.000 |
| current | normal_noise | ram | 0 | 0.000 |
| current | normal_noise | tps | 0 | 0.000 |

## Missed events

- selected: 25 missed labelled events.
- current: 39 missed labelled events.

## Limitations

- Synthetic scenarios only; results do not establish production performance.
