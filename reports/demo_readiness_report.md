# Demo Readiness Report

## Verdict: DEMO_READY_WITH_LIMITATIONS

The application was demonstrated end to end using disposable databases. A
real-time worker persisted changing CPU, RAM, and TPS samples at the configured
one-second cadence and continued after a worker restart. The local FastAPI
service and dashboard returned live data. A dashboard-triggered, sustained CPU
injection produced an official 15-minute `HIGH_ANOMALY` decision and rendered
in the dashboard.

This verdict is limited to the tested setup. A clean database does not
automatically have the seven valid same-session, same-slot historical buckets
needed for an official decision. Do not promise an alert until the selected
baseline is ready and the 15-minute target window has completed. This work does
not validate detector recall, precision, false-positive rate, or the 98%
recall target.

## Verified behavior

| Area | Result |
|---|---|
| Telemetry worker | Actual real-time process produced CPU, RAM, and TPS records with one-second timestamp spacing; values changed over time. |
| Restart | Restarted worker on the same disposable database and observed new persisted samples continue. |
| API and dashboard | Health, latest telemetry, completed 15-minute decisions, anomaly events, early warnings, and dashboard route responded successfully. Dashboard polling is every three seconds; no separate frontend build or process is required. |
| Early-warning endpoint | The API previously reprocessed historical short windows and timed out. It now processes only the latest completed window, matching the worker scheduler. Response time on the tested fixture was 135 ms, versus a prior 30.275-second timeout. |
| Manual injection | Clicked the dashboard control for CPU HIGH at 95%, duration 900 seconds, with no scheduled start. The worker recorded exactly 900 injected samples from 12:45:00 through 12:59:59 IST in a completed 15-minute bucket (100% coverage). |
| Official decision | CPU was `HIGH_ANOMALY`, with target median 95.0%, baseline median 47.655%, score 47.345 versus threshold 6.0, and seven selected historical buckets (`BASELINE_READY`). RAM and TPS were `NORMAL`. |
| Dashboard result | After filtering to the tested date, active session, and `HIGH_ANOMALY`, the dashboard displayed the 12:45 IST CPU decision and its ready baseline. |
| Focused regression tests | 74 passed across `test_short_window.py`, `test_15m_api.py`, `test_demo_injection.py`, `test_generator.py`, and `test_simulation_mode.py`; one existing Starlette/httpx deprecation warning. No full suite was run. |

The injection and 15-minute decision checks used a disposable accelerated
simulation database with generated reference windows. They prove the UI-to-
worker-to-database-to-detector-to-API/dashboard path for that fixture; they are
not production data or an independent detector reliability evaluation.

## Changes made

- `telemetry/api.py`: bounded early-warning API work to the latest completed
  window. This does not change the detector, thresholds, scoring, readiness,
  baseline construction, or 15-minute aggregation.
- `tests/test_short_window.py`: added regression coverage for the API's
  latest-only processing behavior.
- `README.md`: documented the endpoint behavior and corrected the demo
  injection description to match the current CPU/RAM/TPS target controls.

No detector logic, configuration, or dashboard behavior was changed. No
production or historical database was used for test writes.

## Protected database integrity

The following SHA-256 values match the previously recorded pre-test values:

| Database | Size | SHA-256 |
|---|---:|---|
| `data/telemetry.db` | 536,576 bytes | `FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB` |
| `data/historical_synthetic_7d.db` | 334,479,360 bytes | `E84F15630DC9ED97ED33C70275939F2B1E6E873D9D94B3C1C86E14355239064D` |
| `data/simulation_60x.db` | 14,946,304 bytes | `C5DC43AF8656360381CCF6AFC7AFBD1B425B5E4E3E91AB1FC47F06CDDB8953D5` |

All verification and injection writes were directed to named databases under
the system temporary directory. Those temporary databases and SQLite
sidecars were removed after the processes stopped.

## Remaining limitations

- The official detector analyzes completed 15-minute buckets; a brief
  injection does not guarantee a confirmed alert.
- A new database may report `INSUFFICIENT_DATA` until seven comparable valid
  historical buckets exist for the same session and exact slot.
- The successful alert used accelerated synthetic history; behavior against
  the protected production/demo database was intentionally not tested.
- Telemetry is labeled `NSE_SIM`; it is synthetic demonstration data, not live
  exchange telemetry.
- Only the focused regression set was run. Long-running production operation,
  detector reliability targets, and non-loopback deployment were not evaluated.

