# Phase 11.21 Injection Monitor Validation

## Result

**Implemented and validated on an isolated synthetic database.** Phase 11.21 adds injection-scoped API and dashboard traceability without changing detector scoring, thresholds, configuration, or evaluation windows. The Phase 11.20 focused regressions passed. The verified API and worker were stopped after evidence collection; the isolated database was retained.

## Changed files

- `telemetry/phase11_21_injection_monitor.py` — assembles lifecycle, exact injection/sample counts, Phase 11.18 decisions, and the completed buckets containing injected samples.
- `telemetry/storage.py` — retrieves a persisted metric injection by exact ID.
- `telemetry/api.py` — adds `GET /api/demo/metric-injection/monitor` and removes the unrelated latest-bucket fallback from the current live endpoint.
- `telemetry/phase11_18_live.py` — preserves injection provenance for insufficient-baseline decisions and corrects live sidecar initialization; scoring is unchanged.
- `dashboard/index.html` — adds the Live Injection Monitor below the injection controls.
- `dashboard/dashboard.js` — displays lifecycle, current-injection detector results, telemetry/sample counts, event feed, and chart annotations; historical events remain separate.
- `dashboard/styles.css` — styles the monitor and detector states.
- `tests/test_phase11_21_injection_monitor.py` — adds six API/provenance/lifecycle tests.

No Phase 11.10 or Isolation Forest implementation/configuration, Phase 11.16 code or databases, or Phase 11.18 evaluation artifacts were edited.

## Isolated controlled CPU injection

The test used a fresh isolated database, not a byte-for-byte copy of the Phase 11.20 database:

- Primary DB: `data/phase11_21_e2e.sqlite3`
- Sidecars: `data/phase11_21_e2e.phase11_18-live.sqlite3` and `data/phase11_21_e2e.experimental-shadow.sqlite3`
- Injection ID: `0d9ca0a6-3d46-4d85-9baa-bcd922e38928`
- Requested event: CPU HIGH, target 100%, 30 simulated seconds
- Persisted lifecycle: `completed`; no execution error
- Persisted and independently matched telemetry samples: **30 / 30**
- Persisted injection interval: `2026-11-06T04:29:42Z` through `2026-11-06T04:30:12Z`; injected sample timestamps run from `04:29:42Z` through `04:30:11Z`

### Phase 11.18 rolling result

The exact-ID API response contains a `HIGH_ANOMALY` CPU decision with score **8.5788**, threshold **4.0**, `BASELINE_READY`, and severity `UNRATED`. Its 60-second window is `04:30:01Z`–`04:31:00Z`, evaluated at `04:31:00Z`; the window contains injected samples and follows the completed injection. The earlier exact-ID CPU decision was `NORMAL` (score 3.5888).

The persisted decision reports `detection_latency_seconds: 59`, but its `injection_start_utc` is null. The injection record timestamps independently place the evaluation 78 seconds after the recorded start and 49 seconds after the last injected sample. The latency field's origin therefore cannot be reconciled exactly from the persisted record; the 59-second value is reported as stored, not substituted for the timestamp differences.

### Completed 15-minute detector results

The injected samples crossed a bucket boundary. Each bucket was complete (900 samples), and results were withheld from current-injection cards until processing had persisted:

| Bucket UTC | Current injection / normal samples | Phase 11.10 CPU | Isolation Forest CPU | CPU agreement |
|---|---:|---|---|---|
| 04:15–04:30 | 18 / 882 | `HIGH_ANOMALY`, score 31.2638 | `NORMAL`, score -0.0447 | `DISAGREE` |
| 04:30–04:45 | 12 / 888 | `HIGH_ANOMALY`, score 36.6745 | `NORMAL`, score -0.0457 | `DISAGREE` |

RAM and TPS were `NORMAL` for both models in both buckets. Bucket decisions do not store an injection ID themselves; the monitor associates them with this injection only because exact-ID telemetry samples occur within those exact bucket intervals. The API and browser output showed that association explicitly.

## API and browser verification

Verified HTTP 200 responses from:

- `GET /api/health`
- `GET /api/demo/metric-injection/monitor?injection_id=0d9ca0a6-3d46-4d85-9baa-bcd922e38928`
- `GET /api/experimental/live`

The monitor returned lifecycle `EVALUATED`, worker status `RUNNING` during the check, 30 persisted and 30 observed injected samples, and two evaluated containing buckets. Browser verification at `http://127.0.0.1:8002/dashboard/` showed the monitor, exact injection ID, Phase 11.18 CPU event, completed bucket cards, scores, detector disagreements, and the same ID on the bucket event feed. During the controlled run, polling changed the view from `ACTIVE`/waiting to evaluated results without a manual page refresh. Browser console errors and failed requests were empty on the verification reload.

## Validation commands and results

```powershell
python -m pytest -q tests\test_phase11_21_injection_monitor.py tests\test_phase11_20_live.py tests\test_phase11_18_detector.py tests\test_experimental_shadow.py tests\test_api.py
```

**22 passed** (65.17 seconds). The only emitted warning was the existing `pytest-asyncio` future default for fixture loop scope.

Also passed:

```powershell
node --check dashboard\dashboard.js
python -m py_compile telemetry\phase11_21_injection_monitor.py telemetry\api.py telemetry\phase11_18_live.py telemetry\storage.py
```

SQLite `PRAGMA integrity_check` returned `ok` for the isolated primary database and both sidecars. Tests explicitly cover exact Phase 11.18 ID filtering, no-detection behavior, waiting until bucket processing, unrelated buckets, unsupported sessions, persisted worker errors, and stale workers.

## Protected SHA-256 checks

Current hashes were compared with the Phase 11.20 freeze report. Nine recorded values match. The Phase 11.10 selected-configuration file currently hashes to `782148E51688667BE41A271607223EA8E2C71F7972BB0FE62EBF9FB8AFFF1A4A`; this matches the Phase 11.15 and 11.16 reports, but differs from the value printed in the Phase 11.19 and 11.20 reports (those reports omit an `F` in the hash). The configuration was not edited in Phase 11.21. This pre-existing report inconsistency is surfaced rather than silently corrected.

| Protected file | Current SHA-256 |
|---|---|
| `reports/phase11_10_evaluation_selected_config.json` | `782148E51688667BE41A271607223EA8E2C71F7972BB0FE62EBF9FB8AFFF1A4A` |
| `telemetry/experimental_shadow.py` | `9A05FB6D967981F290EC31DA7F17BC85C5E43DE24E094A9D1DA35A57B17849A6` |
| `telemetry/phase11_16_evaluation.py` | `F2E87638687A8565A7BA7445D483E80ECDAE64B35E5EFF983A9FF6C1C66AABDE` |
| `data/phase11_16_eval_final.sqlite3` | `A2ECC06DA53E927A709D7059F1E5E0867C130ED760D8071EDA9E3D2EDE5D2538` |
| `data/phase11_16_live.sqlite3` | `50C74B3737A6805FC95071417B3B16B2BB6E954BB1BF3A2466E56AA83B377253` |
| `data/phase11_16_live.experimental-shadow.sqlite3` | `E954CFF599A7F9C156A7B1BDE7DC5FAEEA8670744CEABA36DE6149FF9151D532` |
| `reports/phase11_18_final_evaluation.md` | `A06526C9C0DC87FF03A37A3952A0DF7E5501FEF2C30E46CC9312B2ACE5958546` |
| `reports/phase11_18_model_comparison.json` | `19069073C8188E31A547908979C8EFC2964E1FAC59F5B53F4E061D0F6AA3860F` |
| `reports/phase11_18_test_results.json` | `7C58A788FE340F9459C1DB5CD766127673C059F0BAE28579B8BE69301E658BC5` |
| `data/phase11_18_holdout_v2.sqlite3` | `EC96C29ABC22F067F1518135553C75562C11DB5136A47D4636F613D605066AD2` |

## Limitations and freeze

- The isolated DB was newly generated for the test rather than copied from the Phase 11.20 demo DB.
- Accelerated simulation timestamps are historical relative to wall time, so the global dashboard header can say `Stale data` even while the test worker had been writing. The injection monitor separately reports worker status from persisted DB activity.
- The injection crosses two 15-minute buckets. Phase 11.10 and Isolation Forest results are bucket-level, not a per-injection causal attribution; the exact-sample-to-bucket relationship is shown, without claiming those bucket results are exclusively caused by this injection.
- Phase 11.18 severity remains `UNRATED`; detector decision windows differ by design (rolling 60 seconds versus completed 15 minutes).
- The Phase 11.20 selected-config hash typo remains in the historical report and is not changed here.

The implementation is frozen after the above verification. The isolated test services were stopped; the isolated database and sidecars remain available for review.

For another isolated replay, run from the project root in separate PowerShell windows:

```powershell
$env:TELEMETRY_SIMULATION_DATABASE_PATH='data\phase11_21_e2e.sqlite3'
$env:TELEMETRY_SIMULATION_SPEED='60'
.\.venv\Scripts\python.exe -m telemetry.worker --database data\phase11_21_e2e.sqlite3 --simulation-start-utc 2026-11-06T03:45:00Z
```

```powershell
$env:TELEMETRY_SIMULATION_DATABASE_PATH='data\phase11_21_e2e.sqlite3'
$env:TELEMETRY_SIMULATION_SPEED='60'
.\.venv\Scripts\python.exe -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8002
```

Open `http://127.0.0.1:8002/dashboard/`. These commands resume the existing isolated DB; use a different explicit database path for a fresh run.
