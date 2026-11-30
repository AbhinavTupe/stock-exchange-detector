# Phase 11.11 - Fast Validation of Phase 11.10 on Demo Data

## Verdict: INSUFFICIENT_DATA

**Phase 11.10 is not suitable for integration on this evidence.** The configured default database has no complete raw 15-minute telemetry windows. A separate accelerated demo has complete target buckets, but its prior-day references are summary-only. The frozen detector could not be scored without fabricating its required per-second baseline. No threshold was retuned.

## Database selection and protection

- The configured default is [telemetry.db](../data/telemetry.db): no `.env` or database environment overrides are present, simulation speed defaults to 1, and no active worker/API process was identified. The report therefore identifies the configured default, not a live process connection.
- Separately inspected [simulation_60x.db](../data/simulation_60x.db), marked `accelerated_simulation` at 60x. It contains Phase 11 15-minute decisions and a separate, internally consistent 900-sample injection; its results are shown as supplementary and are not combined with the default database.
- Both databases were opened read-only. No writes, migrations, injections, resets, or code changes were made.

## Primary configured database: telemetry.db

- **Raw telemetry:** 478 samples across 3 UTC dates, from 2026-10-27T11:27:43.489098+00:00 to 2026-11-02T17:17:41.911348+00:00.
- **Baseline/data readiness:** 0 complete 900-second raw buckets. The database has 600 stored 15-minute CPU analyses; all 600 are `INSUFFICIENT_DATA`. The maximum target count is 276 samples, below the detector's 900-sample input requirement.
- **Recorded incident:** 1 CPU HIGH injection (+30 points; 10 samples reported by the injection state). The database has 32 `anomaly_injected` sample markers total, but only 9 fall inside this record's start/stop interval. This ground-truth mismatch prevents reliable sample-level precision/recall.
- The 15-minute analysis overlapping the injection is `INSUFFICIENT_DATA` (276 target samples; 17 stored anomaly-count field). It is not a valid detected/missed 15-minute decision.
- The per-second CPU detector has 12 grouped events and 17 anomaly observations. 1 event overlaps the injection interval (9 samples, medium, peak score 2.03); this is an overlap, not confirmed incident recall, given the marker mismatch.

## Supplementary accelerated demo: simulation_60x.db

- 26,181 samples and 60 persisted 15-minute bucket summaries; 35 prior-day rows have summaries but no stored raw second-level traces.
- One distinct CPU HIGH injection labels 900 samples across two buckets.
- Official 15-minute CPU output: 25 decisions; 4 `BASELINE_READY` and 21 `INSUFFICIENT_DATA`. All 4 ready decisions were `NORMAL`.
- Injection overlaps: NORMAL at 12:00 IST (baseline ready, score 0.145) and INSUFFICIENT_DATA at 12:15 IST (baseline unavailable). The stored 15-minute detector did not flag the event; only one overlap window had a ready baseline.
- Separate per-second CPU diagnostic output includes 761 events and 11,412 observations; one critical event (900 samples, peak score 13.17) overlaps that injection exactly. It flagged 900/900 recorded injected samples (sample recall 100%, stored timestamp delay 0 seconds); 900/11,412 alert samples (7.9%) match the recorded injection. That match fraction is not validated overall precision because other samples are not exhaustively labeled. This is not a matched comparison with the Phase 11.10 bucket detector.

## Frozen Phase 11.10 candidate

The selected configuration in [phase11_10_evaluation_selected_config.json](./phase11_10_evaluation_selected_config.json) was used unchanged. It is already marked ineligible for integration.

| Metric/session | Threshold | Minimum abnormal run |
|---|---:|---:|
| cpu:active_trading | 8.0105 | 5 s |
| cpu:closing | 6.5389 | 4 s |
| cpu:opening | 5.5562 | 4 s |
| ram:active_trading | 6.9464 | 4 s |
| ram:closing | 6.6284 | 4 s |
| ram:opening | 6.5698 | 4 s |
| tps:active_trading | 8.3135 | 5 s |
| tps:closing | 5.5069 | 5 s |
| tps:opening | 6.4283 | 4 s |


### Candidate results

| Measure | Result |
|---|---:|
| Baseline-ready target windows (default / accelerated) | 0 / 600; 0 / 25 |
| Evaluated metric decisions | 0 |
| Detected / missed incidents | NOT CALCULABLE |
| Incident recall | NOT CALCULABLE |
| False positives / false-alert episodes | NOT CALCULABLE |
| Sample-level precision | NOT CALCULABLE |
| Detection delay | NOT CALCULABLE |
| RAM/TPS and LOW-direction evaluation | NOT CALCULABLE |

This means the candidate was **not evaluable**, not that it produced zero detections. No baseline series was imputed from bucket medians. The active database's marker mismatch further prevents reliable raw sample-level scoring.

## Official-versus-experimental comparison

No candidate score is available on either database, so compatible-baseline head-to-head comparison is not possible. The CSV contains 600 official default-database analysis windows and 25 supplementary accelerated-demo windows. Candidate score fields are blank and statuses are `NOT_EVALUATED`; these are not zeros. The accelerated store's aggregate references cannot supply the candidate's required seven prior clean, complete, same-slot 900-sample traces.

The verdict is **INSUFFICIENT_DATA**. The previous Phase 11.10 holdout recall is not used as a demo result. Focused validation: `python -m pytest tests/test_experimental_15m.py -q` - **13 passed**.
