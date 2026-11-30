# Phase 11.16 Demo and Model Comparison

## Result

Added a demo-only `--simulation-start-utc` option to the existing 60× sample-driven worker clock, a reproducible six-bucket evaluation using `generate_sample`, saved ground-truth labels, a read-only evaluation API route, and a dashboard comparison panel. Existing APIs and dashboard injection controls are reused. The Phase 11.10 scorer, selected configuration, thresholds, and baseline selection are unchanged.

The evaluation is **SYNTHETIC DATA · SIMULATED MARKET CLOCK · EXPERIMENTAL / DEMO ONLY**, not production validation. Six 15-minute buckets (5,400 samples) contain three normal and three controlled 15-second high-injection buckets, one of each in opening, active/midday, and closing. Metrics are bucket×metric level (18 decisions). Isolation Forest was trained on seven separate clean matched historical buckets, with none of the six test buckets.

## Measured evaluation

| Model | TP | FP | TN | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Phase 11.10 Adaptive Detector | 9 | 0 | 9 | 0 | 1.000 | 1.000 | 1.000 |
| Isolation Forest | 0 | 0 | 9 | 9 | 0.000 | 0.000 | 0.000 |

Confusion matrices (rows: actual anomaly, actual normal; columns: predicted anomaly, predicted normal):

- Phase 11.10: `[[9, 0], [0, 9]]`
- Isolation Forest: `[[0, 9], [0, 9]]`

Phase 11.10’s measured F1 is 1.000 higher on this small controlled fixture. This does **not** establish broader model superiority. The complete decisions, labels, and counts are in [phase11_16_model_comparison.json](./phase11_16_model_comparison.json).

## Actual accelerated live-demo injection

The existing loopback `POST /api/demo/metric-injection` control scheduled a 15-second high CPU/RAM/TPS injection at `2026-11-06T03:52:00Z`. It persisted all 15 samples in the completed 09:15–09:30 IST opening bucket. Phase 11.10 reported `HIGH_ANOMALY` for CPU, RAM, and TPS at `BASELINE_READY`; Isolation Forest returned `NORMAL` for all three (`DISAGREE`). This is an observed result from the isolated accelerated demo database, not production telemetry. The same API control used by the dashboard was exercised; a literal browser-button click was not performed.

| Metric | Phase 11.10 score / threshold | Phase 11.10 result | Isolation Forest score / result |
|---|---:|---|---|
| CPU | 24.1066 / 5.5562 | `HIGH_ANOMALY` | -0.03026 / `NORMAL` |
| RAM | 28.1657 / 6.5698 | `HIGH_ANOMALY` | -0.03026 / `NORMAL` |
| TPS | 32.8865 / 6.4283 | `HIGH_ANOMALY` | -0.03026 / `NORMAL` |

Scoring completed at `2026-11-06T07:57:43.985332Z` after the bucket closed. The scorer does not expose a measurable incident delay for accelerated-simulation origin, so no delay is claimed.

## Implementation and files

- [worker.py](../telemetry/worker.py): optional timezone-aware `--simulation-start-utc`, only accepted with configured 60× simulation.
- [phase11_16_evaluation.py](../telemetry/phase11_16_evaluation.py): deterministic 5,400-sample labelled evaluation generator, separate clean baseline, matched model processing, and bucket-level metrics.
- [api.py](../telemetry/api.py): read-only `GET /api/experimental/evaluation`.
- [index.html](../dashboard/index.html), [dashboard.js](../dashboard/dashboard.js): simulated-demo disclaimer and measured metrics/confusion-matrix display.
- [test_phase11_16_evaluation.py](../tests/test_phase11_16_evaluation.py): metric denominator and evaluation contract tests.
- [phase11_16_smoke_test_results.json](./phase11_16_smoke_test_results.json): smoke evidence and full-suite collection issue.

The evaluated dataset is `data/phase11_16_eval_final.sqlite3`; the earlier first-run fixture `data/phase11_16_eval.sqlite3` is retained separately. The live demo database is `data/phase11_16_live.sqlite3`, with results in `data/phase11_16_live.experimental-shadow.sqlite3`. The Phase 11.15 clean synthetic baseline remains `data/phase11_15_history.sqlite3`. All checked databases returned `PRAGMA quick_check=ok`.

## Validation and limitations

- Focused simulation/detector/API/injection tests: **34 passed**.
- Full suite excluding preserved backup snapshots: `python -m pytest -q --ignore=data` — **312 passed**.
- The new evaluation test module passed **2 tests** after the final labeling update.
- `node --check dashboard\dashboard.js` and Python syntax checks: passed.
- Loopback API and browser: health, dashboard, evaluation, and 7/15/30-day analytics returned HTTP 200; browser showed the accelerated-mode badge and evaluation metrics/confusion matrices.
- Accelerated worker: 60× mode generated 3,648 samples before it was stopped; the injected opening bucket had exactly 900 unique seconds. Additional complete opening and active buckets were observed.
- Default `python -m pytest -q` collection finds six import-file mismatches because preserved backup test copies under `data/backups` share names with active tests. Excluding `data` avoids collecting backup copies; all 312 active tests passed.
- Throughput was lower than nominal 60× due to database/detector work; cadence warnings appeared, but timestamps were continuous and no samples in the completed test bucket were missing.
- Pylance found one deprecation warning for the existing API `contextmanager` helper; no diagnostics were reported for the worker clock option, evaluation generator, or its tests.
- The evaluation is intentionally small, controlled, synthetic, and not a production performance or reliability assessment.

Frozen configuration SHA-256 remains `782148E51688667BE41A271607223EA8E2C71F7972BB0FE62EBF9FB8AFFF1A4A`. Original `data/telemetry.db` and `data/simulation_60x.db` SHA-256 values match the Phase 11.15 pre-change manifest. Neither original database was modified.

## Start commands

See [phase11_16_demo_startup_guide.md](./phase11_16_demo_startup_guide.md). Use a separate accelerated database and `--simulation-start-utc`; never use either original database for the demo worker.
