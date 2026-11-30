# Demo Startup Guide

## What runs where

- The telemetry generator runs inside `telemetry.worker`; there is no separate
  generator process.
- FastAPI serves persisted records and the dashboard. It does not generate
  telemetry.
- The dashboard is bundled HTML/CSS/JavaScript served at `/dashboard/`; there
  is no npm install, frontend server, or build step.
- The worker and API must use the same `DATABASE_PATH`. Keep Uvicorn bound to
  `127.0.0.1`; demo injection is restricted to local access.

The commands below use a disposable real-time database under `%TEMP%` rather
than the project's protected `data/` databases.

## Prerequisites

From the project directory, create the environment and install dependencies if
they are not already installed:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Python 3.11 or newer is supported. The verified workspace used Python 3.14.3.
If PowerShell blocks activation, run
`Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` in that terminal,
then activate again.

## Terminal 1 — telemetry worker

Open PowerShell in the project directory and run:

```powershell
$demoDir = Join-Path $env:TEMP 'ArivitiDemo'
New-Item -ItemType Directory -Force -Path $demoDir | Out-Null
$env:DATABASE_PATH = Join-Path $demoDir 'telemetry.db'
$env:TELEMETRY_SIMULATION_SPEED = '1'
& .\.venv\Scripts\python.exe -m telemetry.worker
```

Expected: the worker logs that it is in `REAL-TIME` mode and prints persisted
sample JSON. CPU, RAM, and TPS should be present; the default sampling interval
is one second. Leave this terminal running.

## Terminal 2 — FastAPI backend

Open a second PowerShell terminal in the project directory. Set the same
database path and start the API:

```powershell
$demoDir = Join-Path $env:TEMP 'ArivitiDemo'
$env:DATABASE_PATH = Join-Path $demoDir 'telemetry.db'
$env:TELEMETRY_SIMULATION_SPEED = '1'
& .\.venv\Scripts\python.exe -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8000
```

Expected: `Uvicorn running on http://127.0.0.1:8000`. Start the worker first so
the database schema exists before API health checks.

## Terminal 3 — smoke checks

Run these commands from any PowerShell terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
Invoke-RestMethod 'http://127.0.0.1:8000/api/telemetry?limit=1'
Invoke-RestMethod 'http://127.0.0.1:8000/api/telemetry/15m?limit=20'
Invoke-RestMethod 'http://127.0.0.1:8000/api/anomaly-events?limit=20'
Invoke-RestMethod 'http://127.0.0.1:8000/api/telemetry/early-warnings?limit=20'
```

Expected: health reports `status = ok`; telemetry returns newest-first
persisted samples. Empty event or decision lists are valid when no event or
completed window exists yet. Open the dashboard at
<http://127.0.0.1:8000/dashboard/>.

## Manual anomaly demonstration

1. Confirm the dashboard shows fresh samples and no API error.
2. In **15-Minute Anomaly Analysis**, choose the trading date and session for a
   slot whose baseline reports `BASELINE_READY` with seven valid comparable
   historical buckets.
3. In the injection controls, select CPU only, direction `HIGH`, target `95`,
   duration `15 minutes (900 seconds)`, and leave the optional start time blank.
4. Click **Start Injection**. Wait for `Injection completed`; verify the
   reported timestamps and sample count.
5. Wait for the affected 15-minute bucket to close. Query the API with the
   trading date and session, or filter the dashboard to `HIGH_ANOMALY`, and
   inspect the CPU decision.

The API queues the request; only the worker generates and persists injected
samples. A clean database will not necessarily have a ready same-slot baseline.
Do not treat an `INSUFFICIENT_DATA` result as a detector alert, and do not
promise a confirmed alert from a one-minute injection. The successful
verification used a disposable accelerated fixture with seven historical
reference buckets; that fixture is not shipped or used by these startup
commands.

## Optional accelerated simulation

For a disposable accelerated run, use separate live and simulation paths in
both terminals:

```powershell
$demoDir = Join-Path $env:TEMP 'ArivitiDemo'
New-Item -ItemType Directory -Force -Path $demoDir | Out-Null
$env:DATABASE_PATH = Join-Path $demoDir 'unused-live.db'
$env:TELEMETRY_SIMULATION_DATABASE_PATH = Join-Path $demoDir 'simulation_60x.db'
$env:TELEMETRY_SIMULATION_SPEED = '60'
```

Then run the worker/API commands above in their respective terminals. At 60x,
the worker advances about one simulated minute per real second. The accelerated
database is not the protected `data/simulation_60x.db`. A fresh simulation
database still needs valid same-session, same-slot historical buckets before
the official 15-minute detector can report a ready baseline.

## Stop and troubleshoot

- Stop the worker and API with **Ctrl+C** in their respective terminals.
- `status = degraded` or HTTP 503: start the worker first and verify both
  terminals set the identical database path.
- No new telemetry: verify the worker is still running and check that its
  `DATABASE_PATH` matches the API's.
- `INSUFFICIENT_DATA`: wait for or provide seven valid comparable historical
  buckets for that session and exact slot; a new database starts without them.
- No confirmed injection alert: verify direction and target agree, the target
  bucket completed, and its baseline was ready. The detector does not guarantee
  an alert for every injection.
- Keep the API on loopback. Do not expose demo injection to a network.

