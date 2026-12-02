# PostgreSQL cutover

PostgreSQL is an optional read backend. SQLite remains the primary write
database, and defaults remain `TELEMETRY_READ_BACKEND=sqlite` and
`TELEMETRY_WRITE_MIRROR=off`.

## Prerequisites

- Complete the Stage 1 copy into a dedicated, non-protected PostgreSQL schema.
- Set `TELEMETRY_POSTGRES_DSN` in the process environment. The cutover profile
  stores only the environment-variable name, never the DSN.
- Keep the SQLite source available and use its exact path for each command.

The Stage 1 copy command is:

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_copy --source .\data\telemetry.db --schema $env:TELEMETRY_POSTGRES_SCHEMA
```

The source is opened read-only. Do not use `--replace` against a shared
database/schema; that option is destructive.

## Check and enable

Check the copy before switching:

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover check --source .\data\telemetry.db --schema $env:TELEMETRY_POSTGRES_SCHEMA
```

The report includes PostgreSQL reachability, schema existence, per-table
SQLite/PostgreSQL row counts, Stage 1 parity verification, and the newest
`telemetry_samples` timestamp lag. The default lag limit is five seconds and
can be changed with `--max-lag-seconds`. The local API mirror-failure count is
included when its health endpoint is reachable. The command exits successfully
only when parity passes and the lag is within the limit.

Enable performs an idempotent backfill, repeats readiness checks, and writes
the local, gitignored `.env.postgres` profile only if every required check
passes:

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover enable --source .\data\telemetry.db --schema $env:TELEMETRY_POSTGRES_SCHEMA
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover status
```

On startup, the application and worker load `.env.postgres` after `.env`.
Explicit process environment variables take precedence. Restart the API and
worker after enabling so the PostgreSQL read backend and write mirror take
effect. If using a custom `--profile` path, set `TELEMETRY_PROFILE_FILE` to
that path in the process environment before startup.

When `TELEMETRY_READ_BACKEND=postgres`, PostgreSQL request-time query failures
return HTTP 503; the API does not fall back to SQLite.

## Rollback

Rollback does not connect to PostgreSQL and does not read, delete, or modify
SQLite. It writes the local profile to `read=sqlite` and `mirror=off`.
**Rollback takes effect after restarting the API and worker.**

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover rollback
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover status
```

## Limitations

- SQLite remains the primary database and source of truth; PostgreSQL is an
  optional read copy with asynchronous writes mirrored from SQLite.
- Deletes are not mirrored. A backfill upserts current rows but does not remove
  PostgreSQL-only rows, so a delete or extra PostgreSQL row can make parity
  fail until it is reconciled separately.
- Changes to non-sample tables are mirrored when those tables are next written,
  or can be caught up with a backfill. The telemetry-sample mirror has separate
  position tracking.
- The proposed PostgreSQL schema/migration design has 27 tables, but the
  application's current SQLite database does not necessarily have that
  design. Stage 1 copies the tables actually present in the selected SQLite
  source; do not assume the proposed 27-table schema matches the live app
  database or apply its migration as part of this cutover.
- The API read-backend switch does not move application writes off SQLite.
