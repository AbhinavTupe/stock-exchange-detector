# Project Summary

## Purpose and status

Ariviti Stock Exchange is an experimental/demo telemetry and infrastructure
anomaly-detection project. Generated NSE_SIM samples are synthetic and are not
real exchange data. No real-world detection accuracy is claimed.

## Application

- The worker generates one-second synthetic CPU, RAM, and transaction
  throughput samples; the local FastAPI dashboard reads persisted data.
- SQLite is the application's storage backend. PostgreSQL integration and
  cutover are pending; forecasting is not integrated into the application.
- `anomaly_events` groups alerts from the CPU per-second diagnostic detector.
  Phase 11.18 decisions use a separate SQLite sidecar.

## Detectors

- **Phase 11.10:** established reference detector for completed 15-minute
  bucket-by-metric decisions.
- **Isolation Forest:** independent comparison detector on completed
  15-minute buckets.
- **Phase 11.18:** experimental live adapter, enabled only for 60x simulation
  when `PHASE11_15_BASELINE_DATABASE` is configured. It expects one-second
  samples, evaluates a 60-second window every 15 seconds, and requires both a
  score of at least 4.0 and 10 consecutive samples at 2.5 or more robust
  deviations in the same direction. It compares against seven clean
  same-session/same-slot baselines using median/MAD robust statistics.
  Severity is `UNRATED`.

The Phase 11.18 baseline cutoff defaults to `2026-11-06`. Evaluator and live
adapter callers may override it with the `baseline_cutoff_date` keyword;
values must be valid `YYYY-MM-DD` dates.

## Baseline rebuild verification

The Phase 11.15 history database has clean references through 2026-11-05;
the latest seven selected for each session/slot therefore predate the Phase
11.17 evaluation window, which starts 2026-11-06. A temporary database rebuilt
through `telemetry.phase11_15_history.create_historical_database` also loaded
seven references using cutoff `2026-12-01`, but this was only a loader smoke
test, not leakage-free evaluation evidence. The query uses
`trading_date < cutoff`, so that cutoff can include dates from 2026-11-06
through 2026-11-30, within the 2026-11-06–2026-12-23 evaluation window. For
valid evaluation, verify every selected reference date precedes the evaluation
window; the default `2026-11-06` cutoff enforces that boundary for this
holdout. The temporary database was removed after the smoke test.

## Offline synthetic evaluation

The Phase 11.18 evaluation is **INCOMPLETE**: it tied, rather than improved
upon, Phase 11.10's bucket-by-metric recall. On the 216 bucket-by-metric
holdout decisions, precision/recall/F1 were:

| Detector | Precision | Recall | F1 |
|---|---:|---:|---:|
| Phase 11.10 | 0.9767 | 1.0000 | 0.9882 |
| Isolation Forest | 0.3958 | 0.4524 | 0.4222 |
| Phase 11.18, any 1-minute alarm in bucket | 1.0000 | 1.0000 | 1.0000 |

On the separate set of 12,312 overlapping 1-minute-window-by-metric
decisions, Phase 11.18 precision/recall/F1 were 0.9486/1.0000/0.9736. These
decision units differ; do not compare the minute metrics directly with the
bucket metrics. All results are from synthetic offline evaluation and make no
real-world accuracy claim. Details are in
[reports/phase11_18_final_evaluation.md](reports/phase11_18_final_evaluation.md).

## Limitations and frozen evidence

- Detector windows differ: Phase 11.18 uses rolling one-minute windows;
  Phase 11.10 and Isolation Forest use completed 15-minute buckets.
- Phase 11.18 severity is `UNRATED`; no calibrated severity mapping exists.
- The Phase 11.18 bucket recall tied Phase 11.10, so acceptance remains
  `INCOMPLETE`.
- The Phase 11.21 validation report noted that the selected-configuration
  SHA-256 printed in the Phase 11.19 and 11.20 reports omits an `F`. This
  historical report typo is documented, not altered.
