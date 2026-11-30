# Phase 11.15 Demo Startup Guide

## Database safety

The demo uses three separate files:

- `data\phase11_15_history.sqlite3` — generated normal historical training data; never point the worker at this file.
- `data\phase11_15_live_demo.sqlite3` — continuous one-second demo telemetry and injection controls.
- `data\phase11_15_live_demo.experimental-shadow.sqlite3` — isolated model results.

The original `data\telemetry.db` and `data\simulation_60x.db` are not used or reset. The history generator refuses to overwrite an existing database. To create history on a fresh checkout, use a new path only when it does not exist:

```powershell
if (-not (Test-Path 'data\phase11_15_history.sqlite3')) {
    python -m telemetry.phase11_15_history --database data\phase11_15_history.sqlite3
}
```

The generated history is deterministic with seed `111015`, covers seven prior trading dates, and contains opening, active-trading, and closing windows. Existing demo history remains separate from newly written live telemetry.

## Start the live worker

Open PowerShell in the project directory:

```powershell
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
$env:DATABASE_PATH = 'data\phase11_15_live_demo.sqlite3'
python -m telemetry.worker --database $env:DATABASE_PATH
```

Leave this window running. It writes one real-time sample per second and processes complete 15-minute windows asynchronously. Do not start it against either marked historical database.

## Start the API and dashboard

Open a second PowerShell window in the project directory and set the same environment:

```powershell
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
$env:DATABASE_PATH = 'data\phase11_15_live_demo.sqlite3'
python -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000/dashboard/**. Phase 11.10 is the primary model; Isolation Forest is the only comparison model. Refreshes read the stored result sidecar and do not rerun model scoring. Historical analytics are available from the dashboard's 7-, 15-, and 30-day selector.

Useful local endpoints:

- `GET http://127.0.0.1:8000/api/health`
- `GET http://127.0.0.1:8000/api/telemetry?limit=10`
- `GET http://127.0.0.1:8000/api/experimental/15m?limit=20`
- `GET http://127.0.0.1:8000/api/history?days=7` (also `days=15` and `days=30`)
- `GET http://127.0.0.1:8000/api/demo/metric-injection`

## Demonstrate anomaly injection

In the dashboard's **Controlled metric injection** panel:

1. Select CPU, RAM, TPS, or any combination.
2. Set direction and target values; use values within the shown bounds.
3. Select a duration and click **Start Injection**.
4. Confirm the injected sample counter and values update. The tested 30-second high CPU/RAM/TPS injection completed with 30 marked samples.
5. Injected samples are excluded from baseline training. The model comparison is emitted only after its complete 15-minute target bucket is available.

If the worker is stopped, the UI may show queued injection; start the worker to process it.

## Optional disposable comparison page

The separate fixture at `data\phase11_15_test_eval.sqlite3` is explicitly marked as non-live and contains a completed controlled opening target window. To show its already persisted comparison without changing the live database, start another API in a third PowerShell window:

```powershell
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
$env:DATABASE_PATH = 'data\phase11_15_test_eval.sqlite3'
$env:PHASE11_14_DISPOSABLE_FIXTURE = '1'
python -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8001
```

Open **http://127.0.0.1:8001/dashboard/**. It is labelled **DISPOSABLE TEST FIXTURE — NOT LIVE TELEMETRY**. Do not start a telemetry worker or use the injection controls against this marked fixture.

## Session-time limitation

Only complete, structurally valid 15-minute market-session buckets are scored. The configured session is 09:15–15:30 IST; at 17:30 IST, newly collected samples are off-session and cannot produce a live opening/active/closing comparison. The dashboard must report `INSUFFICIENT_DATA` until a complete supported session window exists. For a 17:30 demonstration, show the live stream/injection on port 8000 and, if model output is needed immediately, show the clearly labelled disposable comparison page on port 8001. Do not call the fixture result a live detection.
