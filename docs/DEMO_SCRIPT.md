# Five-minute demo script

This walkthrough uses the existing accelerated presentation launcher. The
launcher advances its simulated market clock to close in about 5.2 wall-clock
minutes; after close it does not produce new supported-session detector
evaluations ([Phase 11.20 demo runbook](../reports/phase11_20_demo_runbook.md)).

## Before the demo

- Run from the repository root in Windows PowerShell.
- Confirm `.venv`, `data\phase11_15_history.sqlite3`, and an unused local port
  8007 are available. The launcher checks these prerequisites and refuses to
  overwrite a timestamped database.
- Do not set PostgreSQL credentials in this document or echo them to the
  terminal. The optional PostgreSQL segment requires an already configured
  local PostgreSQL service, DSN, and dedicated schema. The Compose service
  also requires its configured password from the local environment or
  `.env`; do not include it in commands or this document.

## Start the stack

```powershell
.\start_demo.ps1
```

**Expected:** the console reports `NSE_SIM presentation demo is ready.`, gives
the dashboard URL `http://127.0.0.1:8007/dashboard/`, reports API health and
baseline-ready normal detector results, and opens the dashboard. These
readiness checks are implemented in [start_demo.ps1](../start_demo.ps1) and
described in the [Phase 11.20 runbook](../reports/phase11_20_demo_runbook.md).

**UNVERIFIED:** this command was not run for the handoff because it creates a
new database and starts worker/API processes.

## Dashboard walkthrough and injection

1. Show the synthetic `NSE_SIM` CPU, RAM, and TPS telemetry, session context,
   event feed, and detector cards. Phase 11.18 is an experimental rolling
   detector; the Phase 11.10 and Isolation Forest cards use completed
   15-minute buckets, so their outputs are not same-window comparisons
   ([Phase 11.20 runbook](../reports/phase11_20_demo_runbook.md)).
2. In **Controlled metric injection**, select CPU, direction `HIGH`, target
   `100`, and duration `30` simulated seconds; start the injection. Wait for
   the completed state and inspect the live detector and injection monitor.
3. Open **Per-minute anomaly evaluations**. Explain that markers are evaluation
   times and counts are flagged evaluations, not unique incidents. The stored
   chart evidence is fixture-only: [desktop screenshot](../reports/browser_check/minute_charts_1280x800.png)
   and [mobile screenshot](../reports/browser_check/minute_charts_390x800.png).

**Fixture-specific reference, not a fresh-run guarantee:** a prior synthetic
fixture recorded a CPU HIGH injection at 100% for 30 seconds; Phase 11.18
detected it after 18 seconds with score 11.2312 versus threshold 4.0. The
15-minute comparison disagreed between Phase 11.10 (`HIGH_ANOMALY`) and
Isolation Forest (`NORMAL`). See the
[Phase 11.20 runbook](../reports/phase11_20_demo_runbook.md). A new run can
produce different outputs or no alert; do not present this example as an
accuracy claim.

**UNVERIFIED:** dashboard interaction, injection, and chart behavior were not
replayed during this docs-only handoff.

## Optional PostgreSQL mirror outage and rollback

This is an optional, pre-staged segment, not part of the default SQLite demo.
Use only a dedicated local PostgreSQL service and schema, never a shared
database. PostgreSQL mirror setup and restart/rollback behavior are described
in [PostgreSQL cutover](POSTGRESQL_CUTOVER.md) and
[Stage 1 copy](POSTGRESQL_STAGE1_COPY.md). Keep the DSN in the process
environment using the approved local credential mechanism; do not paste it
into this file, shell history, or logs.

Start the dedicated Compose service and set the schema name:

```powershell
docker compose up -d postgres
$env:TELEMETRY_POSTGRES_SCHEMA = 'stage1_sqlite_copy'
```

First run `.\start_demo.ps1` with the mirror off. Copy the exact database path
printed as `Database (new)` into `$Source`. Stop the worker and API using the
specific PIDs printed by the launcher before copying. The copy and verification
commands are the existing Stage 1 commands:

```powershell
$Source = 'data\presentation_live_YYYYMMDD_HHMMSS_NNN.sqlite3'
.\.venv\Scripts\python.exe -m telemetry.postgres_copy --source $Source --schema $env:TELEMETRY_POSTGRES_SCHEMA
.\.venv\Scripts\python.exe -m telemetry.postgres_verify --source $Source --schema $env:TELEMETRY_POSTGRES_SCHEMA
```

In separate PowerShell terminals, set the shown environment values in both,
then start the worker in one terminal and the API in the other. The
worker/API commands and demo environment are the existing launcher commands,
pointed at the copied database.

Worker terminal:

```powershell
$Source = 'data\presentation_live_YYYYMMDD_HHMMSS_NNN.sqlite3'
$env:TELEMETRY_SIMULATION_DATABASE_PATH = $Source
$env:TELEMETRY_SIMULATION_SPEED = '60'
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
$env:TELEMETRY_READ_BACKEND = 'sqlite'
$env:TELEMETRY_WRITE_BACKEND = 'sqlite'
$env:TELEMETRY_WRITE_MIRROR = 'postgres'
& .\.venv\Scripts\python.exe -m telemetry.worker --database $Source --simulation-start-utc 2026-11-06T04:48:00+00:00
```

API terminal:

```powershell
$Source = 'data\presentation_live_YYYYMMDD_HHMMSS_NNN.sqlite3'
$env:TELEMETRY_SIMULATION_DATABASE_PATH = $Source
$env:TELEMETRY_SIMULATION_SPEED = '60'
$env:PHASE11_15_ENABLE_DEMO = '1'
$env:PHASE11_15_BASELINE_DATABASE = (Resolve-Path 'data\phase11_15_history.sqlite3').Path
$env:TELEMETRY_READ_BACKEND = 'sqlite'
$env:TELEMETRY_WRITE_BACKEND = 'sqlite'
$env:TELEMETRY_WRITE_MIRROR = 'postgres'
& .\.venv\Scripts\python.exe -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8007
```

To simulate an outage of the dedicated Compose PostgreSQL service:

```powershell
docker compose stop postgres
```

**Expected:** SQLite writes continue; PostgreSQL mirror writes may fail and
are counted/logged. Restore the service:

```powershell
docker compose start postgres
```

Stop the worker and API, then repair missed/stale PostgreSQL rows with the
existing backfill and verify commands, substituting the exact SQLite path
printed by the launcher. Expect backfill to complete and verification to
report matching source/target contents; the Stage 1 guide requires a stopped
source for verification.

```powershell
$Source = 'data\presentation_live_YYYYMMDD_HHMMSS_NNN.sqlite3'
.\.venv\Scripts\python.exe -m telemetry.postgres_backfill --source $Source --schema $env:TELEMETRY_POSTGRES_SCHEMA
.\.venv\Scripts\python.exe -m telemetry.postgres_verify --source $Source --schema $env:TELEMETRY_POSTGRES_SCHEMA
```

Set the mirror explicitly off in both terminals, then restart the worker/API:

```powershell
$env:TELEMETRY_WRITE_MIRROR = 'off'
```

Rollback is a restart, not an in-place switch. PostgreSQL cutover rollback is
a separate command documented in [PostgreSQL cutover](POSTGRESQL_CUTOVER.md);
it resets reads/writes to SQLite and mirror off.

**UNVERIFIED:** PostgreSQL startup, copying, mirror writes, outage, backfill,
verification, and rollback were not run. They require a configured local
database and would write data. Do not claim a successful outage demo without
checking the output of the backfill/verification commands.

## Handoff verification

The following read-only checks were run successfully:

| Command | Result |
|---|---|
| `.\.venv\Scripts\python.exe -m telemetry.worker --help` | Passed; worker usage displayed. |
| `.\.venv\Scripts\python.exe -m uvicorn --version` | Passed; version command returned successfully. |
| `.\.venv\Scripts\python.exe -m telemetry.postgres_copy --help` | Passed; usage displayed. |
| `.\.venv\Scripts\python.exe -m telemetry.postgres_backfill --help` | Passed; usage displayed. |
| `.\.venv\Scripts\python.exe -m telemetry.postgres_verify --help` | Passed; usage displayed. |
| `node --check dashboard\dashboard.js` | Passed with no syntax errors. |
| `git diff --check` | Passed. |

These are CLI-help and syntax checks only; they do not prove successful service
startup or PostgreSQL connectivity. The stack launcher, browser interactions,
injection, and PostgreSQL operations above are intentionally **UNVERIFIED**.
