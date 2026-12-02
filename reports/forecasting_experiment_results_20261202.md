# Experimental CPU/RAM/TPS Forecasting Results

This is an isolated synthetic experiment, not a production evaluation.

## Protocol and validation

- Protocol: [forecasting_experiment_protocol.md](../docs/forecasting_experiment_protocol.md)
- Clean synthetic generator: `telemetry.reference_dataset.iter_samples`, seed `734291`; 1-second observations, 15-second predictions, 60-second horizon.
- LightGBM `4.7.0`; selected validation config: `{"learning_rate": 0.07, "min_child_samples": 10, "n_estimators": 250, "num_leaves": 15}`.
- Time-ordered splits: train `2026-06-01`–`2026-06-14`, validation `2026-06-16`–`2026-06-21`, test `2026-06-23`–`2026-06-28`; full-day purge gaps.

## One-time clean test

| Metric | Model | MAE | RMSE | 90% coverage | Mean width |
|---|---|---:|---:|---:|---:|
| cpu | lightgbm_quantile | 0.4695 | 1.0146 | 0.8955 | 2.0372 |
| cpu | naive_last_value | 3.2689 | 4.2154 | n/a | n/a |
| cpu | rolling_statistics_baseline | 0.6743 | 1.3313 | n/a | n/a |
| ram | lightgbm_quantile | 0.4841 | 0.6342 | 0.8872 | 1.9443 |
| ram | naive_last_value | 3.6805 | 4.6404 | n/a | n/a |
| ram | rolling_statistics_baseline | 0.6917 | 0.9543 | n/a | n/a |
| tps | lightgbm_quantile | 17.2915 | 77.3534 | 0.8979 | 87.5533 |
| tps | naive_last_value | 102.7623 | 217.6120 | n/a | n/a |
| tps | rolling_statistics_baseline | 27.6428 | 104.7372 | n/a | n/a |
Baseline and naive models are point forecasts; their interval coverage and width are not applicable.
LightGBM test quantile crossing counts: cpu 0, ram 0, tps 0.

Day-block bootstrap intervals and per-phase metrics are in the JSON.

## Anomaly interaction (information only)

| Metric | Event cases outside/total | Normal cases with false exit/total | Event windows outside/total | Normal windows false exits/total |
|---|---:|---:|---:|---:|
| cpu | 17/20 (0.850) | 10/10 (1.000) | 138/262 (0.527) | 144/560 (0.257) |
| ram | 19/20 (0.950) | 10/10 (1.000) | 181/262 (0.691) | 254/560 (0.454) |
| tps | 20/20 (1.000) | 10/10 (1.000) | 217/262 (0.828) | 478/560 (0.854) |

## Limitations

- Synthetic data and scenarios only; the interval reflects synthetic noise, not calibrated production uncertainty.
- Phase 11.18 scenarios use a separate synthetic generator and are used only for information-only interaction counts, never tuning.
- Results are not production evidence and do not change detector or dashboard behavior.
