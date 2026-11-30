# Phase 11.15 Final Demo Report

## Outcome

The demo integration is implemented with a separate Phase 11.10 primary scoring path and Isolation Forest comparison. Both score the same completed 15-minute CPU, RAM, and TPS vectors and session slot. The Phase 11.10 selected configuration and scorer were not changed. The previous official detector is not shown as a comparison model. The existing experimental API preserves its legacy official-result fields for compatibility, but the dashboard comparison displays only Phase 11.10 and Isolation Forest.

The live worker and dashboard were exercised against a new Phase 11.15 live database, not the existing databases. One full head-to-head result was also verified in a marked disposable target database. The live database subsequently accumulated one complete in-session window and returned `BASELINE_READY` results for all three metrics.

## Changes

- `telemetry/experimental_shadow.py`: Phase 11.10 is serialized as the primary model; a deterministic Isolation Forest is trained on seven clean, same-slot historical buckets and evaluated against the same target samples. Results remain in the separate sidecar database. Existing processing is deduplicated and API reads do not invoke either model.
- `telemetry/phase11_15_history.py`: adds a generator-backed, deterministic, normal-only history database builder. It refuses to overwrite an existing path.
- `telemetry/worker.py`: real-time samples are persisted on whole-second boundaries for exact one-second bucket reconstruction. Sub-second test configurations retain their prior timestamp precision.
- `dashboard/index.html`, `dashboard/dashboard.js`: the comparison section now presents Phase 11.10 as primary and Isolation Forest as the only comparison. It shows readiness, direction, score, agreement, target/baseline values, training count, timestamp, and measurable delay. Existing injection controls and 7/15/30-day analytics remain.
- `tests/test_experimental_shadow.py`, `tests/test_api.py`: update integration and dashboard expectations for the comparison UI and additive API fields.

No changes were made to `telemetry/experimental_15m_v1.py`, the Phase 11.10 selected configuration, `telemetry/detector.py`, or the official detector scoring logic. No API route path changed. `GET /api/experimental/15m` adds the model-comparison fields and preserves the legacy official-result fields and `agreement` meaning. The distinct `model_agreement` field reports Phase 11.10 versus Isolation Forest. In the verified live response, the official compatibility fields were `INSUFFICIENT_DATA` / `null` / `UNAVAILABLE`, while `model_agreement` was `AGREE`; the dashboard does not display the official detector as a competing model.

## Databases and backups

| Purpose | Path | Evidence |
|---|---|---|
| Generated historical baseline | `data/phase11_15_history.sqlite3` | 157,500 samples; 7 trading dates (2026-10-28 through 2026-11-05); 175 complete clean buckets; opening 21, active trading 126, closing 28; seed 111015; 65,204,224 bytes; SHA-256 `2dfb9788e573447e78ad3ed4dbe14c5238387e4f7accf3e7652b713ca1a2e2f7`; `PRAGMA quick_check=ok`. No injected samples, invalid rows, or duplicate seconds. |
| Separate live demo database | `data/phase11_15_live_demo.sqlite3` | 1,781 persisted samples with exactly one-second timestamp spacing at the final integrity-check snapshot; 30 dashboard-injected samples; `PRAGMA quick_check=ok`. This database is configured for the worker and API. |
| Disposable comparison target | `data/phase11_15_test_eval.sqlite3` | Marked non-live fixture with 900 samples, 15 injected seconds, a complete opening target bucket, and a separate comparison sidecar. `PRAGMA quick_check=ok`. |
| Pre-change backups | `data/backups/phase11_15_prechange_20261106_1227/` | Source, dashboard, tests, reports, selected config, and original database copies plus `prechange_manifest.json`. |

SHA-256 checks matched the pre-change manifest for the original `data/telemetry.db` (`FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`), `data/simulation_60x.db` (`C5DC43AF8656360381CCF6AFC7AFBD1B425B5E4E3E91AB1FC47F06CDDB8953D5`), and the frozen selected configuration (`782148E51688667BE41A271607223EA8E2C71F7972BB0FE62EBF9FB8AFFF1A4A`). The live worker wrote only to its new database.

## Head-to-head evidence

The controlled disposable opening-window test used the same 900 target samples for both models and 6,300 normal training samples for Isolation Forest. Fifteen target seconds contained simultaneous CPU, RAM, and TPS injections.

| Metric | Phase 11.10 primary | Frozen threshold | Isolation Forest | IF outlier samples | Model agreement |
|---|---:|---:|---|---:|---|
| CPU | `HIGH_ANOMALY` / `HIGH`, score 26.427 | 5.5562179807301595 | `NORMAL`, mean score -0.0309354 | 22.78% | `DISAGREE` |
| RAM | `HIGH_ANOMALY` / `HIGH`, score 19.678 | 6.569800949137539 | `NORMAL`, mean score -0.0309354 | 22.78% | `DISAGREE` |
| TPS | `HIGH_ANOMALY` / `HIGH`, score 26.640 | 6.428272825650159 | `NORMAL`, mean score -0.0309354 | 22.78% | `DISAGREE` |

These are observed outputs, not a claim that Isolation Forest detected the injected incident. Its window decision uses the mean decision-function score; the per-sample outlier percentage is reported separately. Detection delay was not measurable for the disposable target because it has no live incident-onset timestamp.

The live worker also completed its first full active-trading window, 12:45–13:00 IST. It produced three `NORMAL` Phase 11.10 results and three `NORMAL` Isolation Forest results, all with `model_agreement=AGREE`, `BASELINE_READY`, seven clean Phase 11.10 reference buckets, and 6,300 Isolation Forest training samples. The official compatibility fields were `INSUFFICIENT_DATA`, `null`, and `agreement=UNAVAILABLE`; they are not rendered in the comparison. No delay was claimed because this window had no injected incident. The dashboard at `http://127.0.0.1:8000/dashboard/` rendered these live results. The dashboard at `http://127.0.0.1:8001/dashboard/` rendered the explicitly labelled disposable injected comparison. Browser verification confirmed the old official detector is not shown as a comparison.

| Live metric | Phase 11.10 status / direction | Score / frozen threshold | Isolation Forest status / mean score | IF outliers | Model agreement |
|---|---|---:|---|---:|---|
| CPU | `NORMAL` / `HIGH` | 5.9875 / 8.0105 | `NORMAL` / -0.04866 | 17.78% | `AGREE` |
| RAM | `NORMAL` / `LOW` | 3.6891 / 6.9464 | `NORMAL` / -0.04866 | 17.78% | `AGREE` |
| TPS | `NORMAL` / `HIGH` | 4.3021 / 8.3135 | `NORMAL` / -0.04866 | 17.78% | `AGREE` |

## Validation

- Focused regression command: `python -m pytest -q tests/test_experimental_shadow.py tests/test_experimental_15m.py tests/test_api.py tests/test_history_api.py tests/test_demo_injection.py tests/test_bucket_analysis.py` — **78 passed** after the API compatibility projection change.
- `node --check dashboard\dashboard.js` — passed.
- Pylance file diagnostics for the changed worker and history builder — no diagnostics; syntax checks for the shadow scorer and history builder — no syntax errors.
- Real-time worker smoke test — final database has 1,781 samples, unique timestamps at exactly 1.0-second intervals, 30 injected samples, no worker crash observed; live database integrity `ok`.
- Dashboard injection control — submitted simultaneous CPU/RAM/TPS high injection for 30 simulated seconds; API reported `completed`, 30 samples, and the newest persisted injected samples carried the injection marker and exact requested metric values.
- Final loopback API smoke test — health, telemetry, detector comparison, 7/15/30-day analytics, injection status, and dashboard all returned HTTP 200. The live response preserved official compatibility fields (`INSUFFICIENT_DATA`, `UNAVAILABLE`) and separately reported Phase 11.10 / Isolation Forest `NORMAL` / `NORMAL`, `model_agreement=AGREE`.
- API/dashboard — health and telemetry returned successfully; `/api/experimental/15m`, injection status, and `/api/history?days=7|15|30` responded. Browser tested the 7/15/30 selector. Historical analytics returned partial coverage from the existing isolated `reference_v2` CSV (approximately 35.3%, 69.8%, and 84.9%, respectively), not full coverage.
- Duplicate/repeat processing — focused tests verified completed results are stored once and repeated API refreshes do not create more detector records.
- SQLite — generated history, disposable target, and live demo databases passed `PRAGMA quick_check`. The live sidecar contains one completed target window (three metric decisions); its three records were reprocessed with the corrected API compatibility fields. The disposable sidecar contains one injected target window (three metric decisions).

## Demo limitation and readiness

The live worker is configured for the exchange session 09:15–15:30 IST. The requested demo time, 17:30 IST, is outside that session. The live worker can continue collecting one-second off-session telemetry, but those records cannot form a valid opening/active/closing 15-minute bucket. The last completed in-session result remains visible; new off-session samples are not scored until a supported market-session window exists. The 30-second live injection fell into an incomplete bucket because the worker started partway through it, so it was not presented as a detector result. Do not describe the disposable comparison result as a live detection.

For a truthful 17:30 walkthrough, use the primary live dashboard on port 8000 to show ongoing telemetry and the working injection control, and optionally show the explicitly labelled, read-only disposable comparison page on port 8001 for the already completed CPU/RAM/TPS model comparison. A live head-to-head on newly collected data requires a complete 15-minute market-session window; no thresholds or session rules were altered to bypass that requirement.
