# Phase 11.16 Demo Startup

All telemetry is **SYNTHETIC DATA · SIMULATED MARKET CLOCK · EXPERIMENTAL / DEMO ONLY**. This is not production validation. The Phase 11.10 configuration and scoring thresholds remain frozen. Do not run accelerated simulation against `data\telemetry.db` or `data\simulation_60x.db`.

## View the verified results

The labeled evaluation is in `reports\phase11_16_model_comparison.json`; the separate accelerated live-injection DB is `data\phase11_16_live.sqlite3`.

## Start the API and dashboard

From PowerShell in the project directory:

```powershell
$env:TELEMETRY_SIMULATION_SPEED = '60'
$env:TELEMETRY_SIMULATION_DATABASE_PATH = 'data\phase11_16_live.sqlite3'
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
python -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000/dashboard/**. The mode badge identifies accelerated simulation. The Phase 11.16 section shows the measured bucket-level results and confusion matrices. The injection control and comparison read the separate simulation database and model-result sidecar.

## Start a fresh simulated session

Always use a **new database filename**. Example:

```powershell
python -c "from datetime import date; from telemetry.storage import initialize_simulation_database; from telemetry.bucket_analysis import record_market_calendar_day; p='data/phase11_16_fresh.sqlite3'; initialize_simulation_database(p,60); record_market_calendar_day(p,date(2026,11,6),is_trading_day=True,source='Phase 11.16 simulated demo session')"
```

Start the API with `TELEMETRY_SIMULATION_DATABASE_PATH='data\phase11_16_fresh.sqlite3'`, then use the dashboard injection controls to schedule a 15-second HIGH CPU/RAM/TPS injection at simulated 09:22 IST. In another PowerShell window, use the same environment variables and start the worker:

```powershell
$env:TELEMETRY_SIMULATION_SPEED = '60'
$env:TELEMETRY_SIMULATION_DATABASE_PATH = 'data\phase11_16_fresh.sqlite3'
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
python -m telemetry.worker --database data\phase11_16_fresh.sqlite3 --simulation-start-utc 2026-11-06T03:45:00Z
```

The 60× clock writes one sample per simulated second. The first opening 15-minute bucket ends at 09:30 IST; detectors score only after all 900 samples have persisted. At least one complete bucket takes longer than 15 wall-clock seconds on this machine because SQLite and detector work limit throughput.

Use these timezone-aware UTC starts for separate session demonstrations:

- Opening 09:15 IST: `2026-11-06T03:45:00Z`
- Active/midday 10:00 IST: `2026-11-06T04:30:00Z`
- Closing 14:30 IST: `2026-11-06T09:00:00Z`

## Reproduce the labeled comparison

Choose a new DB/output name; the generator refuses to overwrite an existing DB:

```powershell
python -m telemetry.phase11_16_evaluation --database data/phase11_16_eval_rerun.sqlite3 --baseline-database data/phase11_15_history.sqlite3 --output reports/phase11_16_model_comparison_rerun.json
```

The comparison is bucket×metric level and includes six 900-sample windows: one normal and one controlled anomalous bucket in each session. The result is a small synthetic fixture, not evidence of production superiority.
