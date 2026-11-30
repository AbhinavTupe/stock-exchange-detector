# Phase 11.10 — Experimental Detector Reliability Evaluation

## Verdict: INCOMPLETE — Do not integrate

The candidate passed all predeclared synthetic holdout gates, but the Phase 11.8 replay still has 29 unresolved decision disagreements. The overall phase is incomplete; do not integrate.

The official detector, API, worker, dashboard, configuration, and databases were not modified. The candidate remains experimental.

## Validation

- Experimental and baseline-selection tests: 13 passed.
- Repository suite: 305 passed with `python -m pytest --import-mode=importlib tests -q`.
- The default full-suite collection initially failed because backup tests under `data/backups/phase11-prechange-20261104-1208/tests` shadowed same-named tests in `tests/`; importlib mode completed the current test suite.
- One existing Starlette/httpx deprecation warning was reported.

## Phase 11.8 baseline-selection replay

- Recorded official incident decisions: 612.
- Fixed-reference replay disagreements: 29.
- Contexts with changing baseline tuples across incident dates: 103 / 136.

The original Phase 11.8 disposable evaluation databases and runner are absent. The persisted validation report shows that 103 of 136 seed/session/slot/metric contexts had changing first-window baseline tuples across incident dates, consistent with rolling historical eligibility. The current replay held seven training values fixed and therefore was not equivalent. The full source eligibility and recent-date selection rules are implemented and unit-tested in this phase, but the original selected rows and their anomaly-exclusion history cannot be recovered exactly from the report. Consequently the 29 decision disagreements cannot be honestly claimed eliminated.

The source-level eligibility/selection rules and their unit tests are included in the Phase 11.10 evaluator; matching the historical decisions still requires the missing original reference database or equivalent per-bucket history.

## Phase 11.9 false-positive diagnosis

These six old-holdout alerts were reconstructed for diagnosis only. They were not used to select the Phase 11.10 threshold or persistence gate.

| Seed | Date | Session/slot (IST) | Metric | Score / threshold | Longest run | Abnormal samples | Intervals |
|---:|---|---|---|---:|---:|---:|---:|
| 21601 | 2026-10-30 | closing 15:00 | CPU HIGH | 5.1990 / 5.0137 | 2 s | 35 | 33 |
| 21601 | 2026-11-05 | active_trading 12:15 | CPU HIGH | 7.4740 / 7.1023 | 2 s | 52 | 51 |
| 21602 | 2026-10-28 | opening 09:45 | CPU LOW | 5.8759 / 4.9382 | 2 s | 25 | 23 |
| 21602 | 2026-11-03 | closing 14:30 | CPU HIGH | 5.1867 / 5.0137 | 2 s | 26 | 24 |
| 21602 | 2026-11-04 | opening 09:45 | CPU HIGH | 5.0972 / 4.9382 | 1 s | 29 | 29 |
| 21602 | 2026-11-04 | active_trading 14:15 | RAM HIGH | 6.2519 / 6.2307 | 2 s | 31 | 30 |

Across these cases, normal synthetic variability crossed the threshold, with only 1–2 consecutive point-abnormal samples. This supports testing a persistence gate, but the old holdout was not used for parameter selection.

## Calibration and separation

- Calibration seeds: [21701, 21702]; 3000 normal metric decisions.
- Development seeds: [21711, 21712]; results were not used to select parameters.
- Fresh holdout seeds: [21801, 21802]; results were not used to select parameters.
- All dates and seeds are non-overlapping across the Phase 11.10 partitions. Training/reference data and threshold/run-gate calibration contain no incidents.

### Calibration parameters

| Metric/session | Score threshold | Max normal run | Required run |
|---|---:|---:|---:|
| cpu:active_trading | 8.0105 | 4 s | 5 s |
| cpu:closing | 6.5389 | 3 s | 4 s |
| cpu:opening | 5.5562 | 3 s | 4 s |
| ram:active_trading | 6.9464 | 3 s | 4 s |
| ram:closing | 6.6284 | 3 s | 4 s |
| ram:opening | 6.5698 | 3 s | 4 s |
| tps:active_trading | 8.3135 | 4 s | 5 s |
| tps:closing | 5.5069 | 4 s | 5 s |
| tps:opening | 6.4283 | 3 s | 4 s |

## Evaluation results

| Partition | Recall | Detected / total | Normal FPs / decisions | FPR | False-alert episodes | Transition FPs | Sample precision | Sample FPR | Median delay |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Development (diagnostic) | 82.7% | 506/612 | 0 / 1500 | 0.000% | 0 | 0 | 100.0% | 0.000% | 15.0 min |
| Untouched holdout | 82.0% | 502/612 | 0 / 1500 | 0.000% | 0 | 0 | 100.0% | 0.000% | 15.0 min |

### Acceptance gates

- PASS: `incident_recall_at_least_80_pct`.
- PASS: `zero_normal_control_false_positives`.
- PASS: `zero_false_alert_episodes`.
- PASS: `zero_session_transition_false_positives`.
- PASS: `median_detection_delay_at_most_15_minutes`.

Do not claim the 80% recall target unless every holdout acceptance gate passes. No holdout result was used to retune this experiment.

## Limitations and recommendation

- Evaluation uses the project synthetic generator and 2026 market calendar, not production exchange telemetry.
- The Phase 11.8 original disposable database is absent, so the 29 historical decision disagreements remain unresolved.
- The candidate is not integrated into the official pipeline.
- Integration is not recommended unless the missing historical baseline replay is resolved and an independently locked holdout passes all acceptance gates.

Machine-readable per-incident and per-seed results are in `phase11_10_evaluation.json`; calibration settings are in `phase11_10_evaluation_selected_config.json`.
