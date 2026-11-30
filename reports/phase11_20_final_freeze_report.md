# Phase 11.20 Final Freeze Report

## Executive status

| Requirement | Result | Evidence / qualification |
|---|---|---|
| Phase 11.18 live integration | **PASS — experimental/demo-only** | Isolated 60-second rolling adapter; 15-second stride; persisted decisions and API output verified. |
| Active primary detector | **PASS — experimental/demo-only** | `/api/experimental/live` identified Phase 11.18 as primary and returned `READY` / `BASELINE_READY`. |
| Phase 11.10 preserved and operational | **PASS** | Frozen configuration and Phase 11.10/Isolation Forest implementation hashes match the Phase 11.19 record; 16 focused tests passed. |
| Isolation Forest preserved and operational | **PASS** | Same unchanged implementation; returned an independent result for the injected bucket. |
| Same telemetry source | **PASS** | All three outputs use the persisted synthetic feed. |
| Identical samples/window for all three models | **FAIL / limitation** | Phase 11.18 evaluates rolling 60-second windows every 15 seconds; Phase 11.10 and Isolation Forest compare completed 15-minute buckets. They do not consume the exact same decision window. |
| Phase 11.16 code and databases preserved | **PASS** | Protected file hashes match the previous freeze record. |
| End-to-end synthetic flow | **PASS** | Worker → SQLite → detectors → FastAPI → dashboard exercised. |
| Final freeze | **PASS** | No source code changes after implementation validation; this report and runbook are the final documentation deliverables. |

Phase 11.18 is experimental and is not an accuracy claim or production validation. Phase 11.10 remains the frozen established reference. The three-model comparison is not a controlled same-window benchmark because the models retain their different decision windows.

## Implemented files

- `telemetry/phase11_18_detector.py` — generalized the existing Phase 11.18 scorer to accept a 60-sample live target as well as its existing 900-sample buckets.
- `telemetry/phase11_18_live.py` — isolated rolling-window adapter, clean same-session/same-slot references, persisted decisions, readiness, scores and injection linkage. It also reads older sidecar schemas that predate `injection_id`.
- `telemetry/worker.py` — calls the adapter after persisted telemetry at 15-second boundaries in the supported accelerated mode.
- `telemetry/api.py` — exposes live Phase 11.18 and completed-bucket Phase 11.10 / Isolation Forest results through `/api/experimental/live`.
- `dashboard/index.html` — adds a clearly labelled live three-detector section and distinguishes synthetic/offline evaluation.
- `dashboard/dashboard.js` — renders model-specific decisions, scores, thresholds, readiness, timestamps, disagreements, and recent injected detections.
- `tests/test_phase11_20_live.py` — verifies live-size scoring.
- Pre-change backups for the modified application files are under `.phase11_20_backup/20261106-151459/`.

No Phase 11.10 scorer/configuration, Isolation Forest implementation, Phase 11.16 code/database, or Phase 11.18 evaluation artifact was changed.

## Verification results

### Actual injection

The controlled dashboard injection used the isolated database `data/phase11_20_injection_test.sqlite3` and its Phase 11.18 and experimental-shadow sidecars:

- Injection ID: `793e687d-6476-4f8e-9e02-3e0d7878e21b`
- CPU HIGH, target 100%, 30 simulated seconds, 30 labelled samples; no worker execution error.
- Opening-session bucket: `2026-11-06T04:00:00Z`–`04:15:00Z`, exactly 900 samples, 30 injected samples, complete and marked contaminated.
- Phase 11.18: `HIGH_ANOMALY` at `04:09:00Z`, 18 seconds after injection start. The 60-second window was `04:08:01Z`–`04:09:00Z`; score `11.2312`, threshold `4.0`, baseline ready, longest abnormal run 19 seconds. Severity is reported as `UNRATED` because this detector has no calibrated severity mapping.
- Phase 11.10 adaptive comparison: `HIGH_ANOMALY`, score `48.8334`, threshold `5.5562`.
- Isolation Forest: `NORMAL`, score `-0.03394`; the Phase 11.10 / Isolation Forest result was `DISAGREE`.
- The separate legacy official bucket scorer returned `INSUFFICIENT_DATA`; this is distinct from the Phase 11.10 adaptive comparison above.

These are synthetic demonstration results. Phase 11.18's continuing rolling windows can continue to flag elevated values after the injection ends; its decision times are not equivalent to the completed 15-minute bucket timestamps.

### API, dashboard, tests, and storage

- HTTP 200: `/api/health`, `/api/telemetry`, `/api/anomaly-events`, `/api/experimental/live`, `/api/experimental/15m`, `/api/telemetry/15m`, and `/api/history?days=7`, `15`, and `30`.
- The dashboard loaded at `http://127.0.0.1:8000/dashboard/`. Browser verification found **zero console errors and zero failed requests**. The three model cards and prominent synthetic/offline labels were present.
- History API coverage is partial, not complete: 7 days = 3,377 / 10,080 samples (33.502%); 15 days = 14,897 / 21,600 (68.968%); 30 days = 36,497 / 43,200 (84.484%). Charts should not be read as complete-period coverage.
- Persisted Phase 11.18 decisions covered opening (504 rows), active (3,024), and closing (330), at three metric rows per evaluation timestamp. The observed evaluation cadence is 15 seconds.
- SQLite `integrity_check` returned `ok` for the injection-test database and both detector sidecars, and for `data/phase11_20_live_demo.sqlite3` and its Phase 11.18 / experimental-shadow sidecars.
- `python -m pytest -q tests\test_phase11_20_live.py tests\test_phase11_18_detector.py tests\test_experimental_shadow.py tests\test_api.py` — **16 passed**.
- `python -m py_compile telemetry\phase11_18_detector.py telemetry\phase11_18_live.py telemetry\worker.py telemetry\api.py` — passed.
- `node --check dashboard\dashboard.js` — passed.
- The test runner emitted a `pytest-asyncio` future-default deprecation warning; no test failed.

### Protected SHA-256

All values below were recomputed after the changes and match the previous Phase 11.19 freeze record.

| Protected file | SHA-256 |
|---|---|
| `reports/phase11_10_evaluation_selected_config.json` | `782148E51688667BE41A271607223EA8E2C71F7972BB0FE62EBF9B8AFFF1A4A` |
| `telemetry/experimental_shadow.py` | `9A05FB6D967981F290EC31DA7F17BC85C5E43DE24E094A9D1DA35A57B17849A6` |
| `telemetry/phase11_16_evaluation.py` | `F2E87638687A8565A7BA7445D483E80ECDAE64B35E5EFF983A9FF6C1C66AABDE` |
| `data/phase11_16_eval_final.sqlite3` | `A2ECC06DA53E927A709D7059F1E5E0867C130ED760D8071EDA9E3D2EDE5D2538` |
| `data/phase11_16_live.sqlite3` | `50C74B3737A6805FC95071417B3B16B2BB6E954BB1BF3A2466E56AA83B377253` |
| `data/phase11_16_live.experimental-shadow.sqlite3` | `E954CFF599A7F9C156A7B1BDE7DC5FAEEA8670744CEABA36DE6149FF9151D532` |
| `reports/phase11_18_final_evaluation.md` | `A06526C9C0DC87FF03A37A3952A0DF7E5501FEF2C30E46CC9312B2ACE5958546` |
| `reports/phase11_18_model_comparison.json` | `19069073C8188E31A547908979C8EFC2964E1FAC59F5B53F4E061D0F6AA3860F` |
| `reports/phase11_18_test_results.json` | `7C58A788FE340F9459C1DB5CD766127673C059F0BAE28579B8BE69301E658BC5` |
| `data/phase11_18_holdout_v2.sqlite3` | `EC96C29ABC22F067F1518135553C75562C11DB5136A47D4636F613D605066AD2` |

## Database and startup

The running verification instance uses `data/phase11_20_injection_test.sqlite3` so the completed injection and all model results remain visible. The required `data/phase11_20_live_demo.sqlite3` is separate, intact, and has 594 persisted Phase 11.18 decisions; it was also integrity-checked. Both databases and their sidecars are synthetic demo data.

Exact startup commands, API paths, dashboard URL, and stop/troubleshooting instructions are in `reports/phase11_20_demo_runbook.md`. Dashboard URL: `http://127.0.0.1:8000/dashboard/`.

## Remaining limitations

1. The three models share the persisted telemetry source but **not identical input windows**; same-window comparison is not verified and must not be claimed.
2. Phase 11.18 severity is `UNRATED`; it has no calibrated severity scale.
3. 7/15/30-day history is partial.
4. Results use synthetic `NSE_SIM` telemetry and are demo evidence only.
