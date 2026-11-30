# Phase 11.14 Demo Startup Guide

## Live telemetry mode

Run these commands from the project directory in two PowerShell terminals. This
mode uses the database selected by `DATABASE_PATH` (or the existing `.env`
configuration), and the experimental detector is enabled only by the explicit
demo flag.

**Terminal 1 — telemetry worker**

```powershell
Set-Location 'C:\Users\abhin\OneDrive\Desktop\Ariviti Stock Exchange'
$env:PHASE11_14_ENABLE_SHADOW_DEMO = '1'
python -m telemetry.worker
```

**Terminal 2 — API**

```powershell
Set-Location 'C:\Users\abhin\OneDrive\Desktop\Ariviti Stock Exchange'
$env:PHASE11_14_ENABLE_SHADOW_DEMO = '1'
python -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000/dashboard/](http://127.0.0.1:8000/dashboard/).
Stop each process with Ctrl+C. The live database is never reset or recreated.
The experimental result store is a separate `*.experimental-shadow.sqlite3`
sidecar and is not created unless the opt-in flag is set.

The current live database contains 478 irregularly spaced samples and has no
15-minute bucket table yet. It does not establish seven clean, complete,
same-session/same-slot history buckets. The live dashboard should therefore
show `INSUFFICIENT_DATA` or `WARMING_UP`, not a fabricated baseline. A 5:30 PM
IST run is outside the configured market sessions, so it cannot produce a new
completed in-session bucket then.

## Demonstrate both detectors with disposable test data

Use this separate fixture mode if the live database is not ready. It builds a
new database only, refuses an existing path or sidecar, runs the existing
official detector on the fixture, and stores the frozen Phase 11.10 shadow
results separately. It contains seven clean reference buckets and controlled
CPU, RAM, and TPS injected target buckets. Do **not** start the telemetry worker
against this database; its historical-synthetic marker intentionally causes
the worker to refuse it.

**Terminal 1 — create the fixture**

```powershell
Set-Location 'C:\Users\abhin\OneDrive\Desktop\Ariviti Stock Exchange'
$fixture = Join-Path $env:TEMP 'phase11_14_disposable_fixture_20261106.db'
python -m telemetry.phase11_14_fixture --database $fixture
```

If that path already exists, do not delete or overwrite it; choose a new,
unused name and use that same path in both terminals.

**Terminal 2 — serve the fixture without a worker**

```powershell
Set-Location 'C:\Users\abhin\OneDrive\Desktop\Ariviti Stock Exchange'
$env:DATABASE_PATH = Join-Path $env:TEMP 'phase11_14_disposable_fixture_20261106.db'
$env:PHASE11_14_ENABLE_SHADOW_DEMO = '1'
$env:PHASE11_14_DISPOSABLE_FIXTURE = '1'
python -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8001
```

Open [http://127.0.0.1:8001/dashboard/](http://127.0.0.1:8001/dashboard/).
The page header and experimental section explicitly say
`DISPOSABLE TEST FIXTURE — NOT LIVE TELEMETRY`. Verify that CPU, RAM, and TPS
target buckets show both the official result and `Phase 11.10` result, plus
agreement, direction, baseline count, score, and the unmeasurable delay note.
The fixture does not establish production eligibility.

Stop the API with Ctrl+C. Keep the fixture only if you want to reuse it; it is
isolated test data and must not be copied over the live database.

## Endpoints

- Dashboard: `/dashboard/`
- Existing official analysis: `/api/telemetry/15m`
- Experimental shadow read-only results: `/api/experimental/15m?limit=20`
- Health: `/api/health`

Dashboard refreshes only read persisted shadow results; they do not execute the
experimental scorer. The Phase 11.10 candidate remains
`EXPERIMENTAL — NOT APPROVED FOR PRODUCTION`.
