# Phase 11.20 Demo Runbook

## What this demo is

This project generates **synthetic stock-exchange telemetry**. It is not connected to a live exchange. The telemetry worker writes CPU, RAM, and transaction-throughput (TPS) readings to SQLite. The detectors and FastAPI read the persisted stream, and the dashboard displays telemetry, market sessions, injected anomalies, and detector results.

### Detector roles

- **Phase 11.18 — PRIMARY, experimental/demo-only:** checks rolling 60-second windows every 15 seconds. It uses robust median/MAD scoring with clean historical references for the matching session and 15-minute slot. It reports readiness, score, threshold, and an anomaly status. Severity is `UNRATED`, because no calibrated severity mapping exists.
- **Phase 11.10 — SECONDARY / FALLBACK:** the frozen adaptive detector. It evaluates completed 15-minute buckets and is retained unchanged.
- **Isolation Forest — COMPARISON:** an independent comparison model reported with the completed 15-minute bucket result.

All three read the same persisted synthetic telemetry feed. They do **not** make decisions on identical samples/windows: Phase 11.18 uses 60 seconds; Phase 11.10 and Isolation Forest use completed 15-minute buckets. Do not treat their outputs as a same-window benchmark or combine their scores.

## Metrics, sessions, and injection

- **CPU** is processor utilization percentage.
- **RAM** is memory utilization percentage.
- **TPS** is synthetic transaction throughput, measured in transactions per second.
- The worker advances a simulated market clock. The stored phases are opening, active/midday (`active_trading`), and closing; off-session samples can also appear outside market hours.
- The dashboard's controlled injection lets you select CPU, RAM, and/or TPS, a direction/target, and a simulated duration. The worker labels injected samples and persists them. The models then evaluate actual stored samples; the dashboard must not be interpreted as a live exchange feed.

## Current verified instance

At the time of this freeze, the API and worker were running against the isolated verification database:

`data/phase11_20_injection_test.sqlite3`

Its completed CPU injection is available in the dashboard and persisted with model results. The required general demo database `data/phase11_20_live_demo.sqlite3` is separate and intact; replacing the path below with that filename displays its own existing synthetic history, not the injection-test fixture.

**Do not start a second worker or API against a database already in use.** To use the commands below, first stop the current services with `Ctrl+C` in their respective terminals.

## Start the worker and API

Run each command from the project root in a separate PowerShell terminal. Use the same database path in both terminals.

### Presentation shortcut

From the project root, run `.\start_demo.ps1`. It creates a new timestamped database without replacing existing Phase 11.20 data, starts the worker at 2026-11-06 10:18 IST (60x accelerated time), starts the API on port 8007, waits for fresh telemetry and baseline-ready NORMAL results, then opens the dashboard. The accelerated clock reaches 15:30 IST about 5.2 wall-clock minutes after the start; after market close, new detector evaluations are unsupported. The script does not trigger an injection; use the dashboard controls during the presentation.

### Terminal 1 — telemetry worker

```powershell
$env:TELEMETRY_SIMULATION_SPEED = '60'
$env:TELEMETRY_SIMULATION_DATABASE_PATH = 'data\phase11_20_injection_test.sqlite3'
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
python -m telemetry.worker --database data\phase11_20_injection_test.sqlite3
```

### Terminal 2 — FastAPI

```powershell
$env:TELEMETRY_SIMULATION_SPEED = '60'
$env:TELEMETRY_SIMULATION_DATABASE_PATH = 'data\phase11_20_injection_test.sqlite3'
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
python -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8000
```

Open the dashboard at <http://127.0.0.1:8000/dashboard/>.

To run with the general Phase 11.20 demo database instead, change **both** occurrences of `phase11_20_injection_test.sqlite3` to `phase11_20_live_demo.sqlite3`. Do not delete, reset, or replace either database. The worker resumes from persisted data; an existing database may already be outside a market session.

## Check the services

Open these endpoints in a browser or request them from PowerShell:

- Health: `http://127.0.0.1:8000/api/health`
- Recent telemetry: `http://127.0.0.1:8000/api/telemetry?limit=10`
- Recent anomaly events: `http://127.0.0.1:8000/api/anomaly-events?limit=20`
- Three-model output: `http://127.0.0.1:8000/api/experimental/live`
- Phase 11.10 / Isolation Forest buckets: `http://127.0.0.1:8000/api/experimental/15m`
- Telemetry buckets: `http://127.0.0.1:8000/api/telemetry/15m`
- Historical windows: `/api/history?days=7`, `/api/history?days=15`, or `/api/history?days=30`
- Metric injection state: `http://127.0.0.1:8000/api/demo/metric-injection`

Example health check:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
```

The verified history endpoints return HTTP 200, but coverage is partial: 7 days 33.502%, 15 days 68.968%, and 30 days 84.484%. The dashboard should display the available synthetic data, not imply complete-period coverage.

## Run a dashboard injection

1. Open the dashboard and locate **Controlled metric injection**.
2. Select one or more metrics, set direction and target, and choose a simulated duration.
3. Start the injection. Wait for the worker to persist the requested samples.
4. Read the completion state and injection ID in the dashboard or at `/api/demo/metric-injection`.
5. Inspect the live Phase 11.18 result and the completed-bucket Phase 11.10 / Isolation Forest comparison.
6. Expect disagreement: models are independent and use different time windows. `UNRATED` severity is intentional for Phase 11.18.

The verified fixture contains a CPU HIGH injection to 100% for 30 simulated seconds (30 samples). Phase 11.18 detected it after 18 seconds with score 11.2312 versus threshold 4.0. Phase 11.10's adaptive bucket comparison reported `HIGH_ANOMALY` (48.8334 / 5.5562), while Isolation Forest reported `NORMAL` (-0.03394). This is one synthetic demo case, not an accuracy benchmark.

## Stop services and check SQLite

Press `Ctrl+C` in the worker terminal and then in the API terminal.

Optional integrity check (run only after stopping writers):

```powershell
python -c "import sqlite3; c=sqlite3.connect(r'data\phase11_20_injection_test.sqlite3'); print(c.execute('pragma integrity_check').fetchone()[0]); c.close()"
```

The Phase 11.18 and experimental-shadow files are sidecars next to the selected database. Do not remove them while a demo is running.

## Expected successful-demo behavior

- Health returns `status: ok`.
- Telemetry is labelled synthetic (`NSE_SIM`).
- The dashboard shows CPU, RAM, TPS, session context, historical charts, anomaly events, and three detector cards.
- `/api/experimental/live` returns the Phase 11.18 experimental status and recent rolling decisions.
- The bucket comparison shows Phase 11.10 and Isolation Forest independently; their agreement is metric-specific.
- A controlled injection is labelled and its detector results are persisted.

## Troubleshooting

- **Port 8000 already in use:** stop the existing API with `Ctrl+C` before starting another. Do not run two workers on one SQLite database.
- **Database path not found:** run commands from the project root and confirm `data\phase11_15_history.sqlite3` exists before resolving the baseline path.
- **Dashboard does not load or API errors:** check `/api/health`, confirm the API and worker use the same `TELEMETRY_SIMULATION_DATABASE_PATH`, and inspect both terminal logs.
- **No current anomaly:** a normal result is expected unless an anomalous value is present in the evaluated window. A completed injection remains in the verification fixture's history.
- **No fresh Phase 11.18 decisions:** its adapter evaluates at 15-second strides after warm-up in supported market sessions. At off-session times it may show the most recent persisted status instead of a new decision.
- **History shows partial coverage:** this is the current dataset coverage, not an application failure.
- **Old sidecar schema:** the API reader supports a Phase 11.18 sidecar without the newer `injection_id` column; keep the sidecar and check the API response rather than deleting it.
