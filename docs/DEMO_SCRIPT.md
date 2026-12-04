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
- The launcher simulates `2026-11-06`. If `MARKET_CALENDAR_PATH` selects a
  custom CSV, it must mark that date as a trading day. Otherwise, clear the
  variable in this PowerShell session (`$env:MARKET_CALENDAR_PATH = ''`) to use
  the built-in 2026 calendar; this does not edit `.env`.
- Do not set PostgreSQL credentials in this document or echo them to the
  terminal. The optional PostgreSQL segment requires an already configured
  local PostgreSQL service, DSN, and dedicated schema. The Compose service
  also requires its configured password from the local environment or
  `.env`; do not include it in commands or this document.

## Start the stack

```powershell
$env:TELEMETRY_WRITE_MIRROR = 'off'
.\start_demo.ps1
```

**Expected:** the console reports `NSE_SIM presentation demo is ready.`, gives
the dashboard URL `http://127.0.0.1:8007/dashboard/`, reports API health and
baseline-ready normal detector results, and opens the dashboard. These
readiness checks are implemented in [start_demo.ps1](../start_demo.ps1) and
described in the [Phase 11.20 runbook](../reports/phase11_20_demo_runbook.md).

**VERIFIED (2026-12-03):** with the configured custom calendar cleared for this
PowerShell session, the command printed `NSE_SIM presentation demo is ready.`,
`Dashboard: http://127.0.0.1:8007/dashboard/`, `Market calendar:
2026-11-06 is a trading day`, `Phase 11.18 status: NORMAL, NORMAL, NORMAL`,
and `Phase 11.10 statuses: NORMAL, NORMAL, NORMAL` /
`Isolation Forest: NORMAL, NORMAL, NORMAL`. It created
`data\presentation_live_20261203_163931_531.sqlite3`. An earlier attempt with
the custom calendar selected failed its date guard because that calendar ended
on 2026-09-21; no services remained running after the failed attempt.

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

**VERIFIED (2026-12-03):** Playwright loaded the dashboard. A CPU HIGH
injection to 100% for 30 simulated seconds completed with 30 persisted samples
and the monitor displayed `ANOMALY DETECTED`. The dashboard rendered all three
per-minute CPU/RAM/TPS charts. Screenshots were saved locally under the ignored
`reports\browser_check\` directory as
`demo_injection_result_1280x800.png`, `demo_minute_charts_1280x800.png`, and
`demo_minute_charts_390x800.png`.

## Optional PostgreSQL mirror outage and rollback

This is an optional, pre-staged segment, not part of the default SQLite demo.
Use only a dedicated local PostgreSQL service and schema, never a shared
database. PostgreSQL mirror setup and restart/rollback behavior are described
in [PostgreSQL cutover](POSTGRESQL_CUTOVER.md) and
[Stage 1 copy](POSTGRESQL_STAGE1_COPY.md). Keep the DSN in the process
environment using the approved local credential mechanism; do not paste it
into this file, shell history, or logs.

Use a throwaway Compose project with a unique container, database, schema, and
an unused host port 55434 or higher. Do not use the default `ariviti-postgres`
container or port 5434. Keep the configured `POSTGRES_PASSWORD` and
application DSN in the local process environment; do not print either value.

```powershell
$DemoRun = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
$DemoProject = "ariviti-demo-$DemoRun"
$env:POSTGRES_CONTAINER_NAME = "$DemoProject-postgres"
$env:POSTGRES_DB = "ariviti_demo_$DemoRun"
$env:POSTGRES_USER = "ariviti_demo_$DemoRun"
$env:POSTGRES_PORT = '55434'
$env:TELEMETRY_POSTGRES_SCHEMA = "demo_$DemoRun"
docker compose -p $DemoProject up -d postgres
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
then start the worker in one terminal and the API in the other. Use the same
copied database and the same process environment in both. Do not pass
`--simulation-start-utc` when resuming this populated database: the worker
defaults to the next timestamp after the latest stored sample. Replaying the
original fixed start time against an existing copy can collide with stored
timestamps and stop the worker. In each terminal, also set
`TELEMETRY_POSTGRES_DSN` using the approved local credential mechanism and set
`TELEMETRY_POSTGRES_SCHEMA` to the same unique schema used for the copy.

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
& .\.venv\Scripts\python.exe -m telemetry.worker --database $Source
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
docker compose -p $DemoProject stop postgres
```

**Expected:** SQLite writes continue; PostgreSQL mirror writes may fail and
are counted/logged. Check the worker log for mirror failures; the API health
counter is process-local and may not equal the worker's failure count. Restore
the dedicated service:

```powershell
docker compose -p $DemoProject start postgres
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

Tear down only this throwaway project after testing; `--volumes` removes its
isolated PostgreSQL data volume:

```powershell
docker compose -p $DemoProject down --volumes --remove-orphans
```

**VERIFIED (2026-12-03):** source
`data\presentation_live_20261203_170542_325.sqlite3` was copied to unique
container `ariviti-demo-verify-1730-postgres`, database/schema
`demo_verify_1730`, on port 55434. Stage 1 copied 16 tables; verification
reported 16 tables checked and 21 PostgreSQL indexes expected, with 6,623
telemetry rows in both SQLite and PostgreSQL at the initial copy. With the
worker command above, both targets received new rows (6,631 SQLite; 6,639
PostgreSQL). During a 15-second outage, SQLite advanced to 7,298 rows, the
worker log recorded 17 mirror failures, and API health remained `ok` (its
process-local counter reported 1). After restart, backfill reported
`Backfilled 16 tables` and verification printed `Verification PASSED.` The
worker/API restarted with mirror `off` and API health `ok`. The throwaway
container and volume were removed.

**VERIFIED PostgreSQL-primary (2026-12-03/04):** in a unique throwaway
Compose project on ports 55437-55441, 27 controlled writes completed with
zero PostgreSQL parity differences. Stopping PostgreSQL caused durable outbox
growth (12 entries in the measured latency run); health reported
`postgres-primary` and degraded status. Restarting PostgreSQL drained the
outbox to zero. An actual `telemetry.worker` process also continued through a
PostgreSQL outage; after recovery it persisted 74 samples with zero parity
differences. Offline rollback reset the profile to SQLite while PostgreSQL was
stopped and reported the pending outbox state. The measured 10-write SQLite
baseline was p50=4.287 ms/p99=6.972 ms; 10 warmed primary writes were
p50=15.406 ms/p99=26.969 ms, an added p99 of 19.997 ms. Five outage writes
measured p50=5.796 ms/p99=11.484 ms. These are small local samples, not
production latency guarantees. The shared `ariviti-postgres` remained healthy
after each throwaway project was removed.

## Known issues

- No application-code failures remained in the verified flow. The previous
  worker command in this document supplied the launcher's fixed start time
  when restarting against a populated database; that replayed timestamps and
  raised `ValueError: A different telemetry sample already uses this
  timestamp.` The worker command above now omits that argument so it resumes
  after the latest stored sample.
- A configured custom `MARKET_CALENDAR_PATH` that ended on 2026-09-21 caused
  the launcher's 2026-11-06 calendar guard to fail. The prerequisite above now
  explains how to select the built-in calendar or provide complete coverage.

## Handoff verification

**VERIFIED (2026-12-03):** the following read-only checks ran successfully:

| Command | Result |
|---|---|
| `.\.venv\Scripts\python.exe -m telemetry.worker --help` | Passed; worker usage displayed. |
| `.\.venv\Scripts\python.exe -m uvicorn --version` | Passed; version command returned successfully. |
| `.\.venv\Scripts\python.exe -m telemetry.postgres_copy --help` | Passed; usage displayed. |
| `.\.venv\Scripts\python.exe -m telemetry.postgres_backfill --help` | Passed; usage displayed. |
| `.\.venv\Scripts\python.exe -m telemetry.postgres_verify --help` | Passed; usage displayed. |
| `node --check dashboard\dashboard.js` | Passed with no syntax errors. |
| `git diff --check` | Passed. |

The CLI-help and syntax checks alone do not prove service startup or PostgreSQL
connectivity; those were exercised separately in the verified steps above.
