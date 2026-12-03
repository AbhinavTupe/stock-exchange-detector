# PostgreSQL cutover

PostgreSQL is an optional read backend and asynchronous write-through target.
SQLite commits remain authoritative. Defaults remain
`TELEMETRY_READ_BACKEND=sqlite`, `TELEMETRY_WRITE_MIRROR=off`, and
`TELEMETRY_WRITE_BACKEND=sqlite`. Write-through targets the application's
existing SQLite-derived schema, not the superseded 27-table proposal.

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
passes. It sets `TELEMETRY_READ_BACKEND=postgres` and
`TELEMETRY_WRITE_BACKEND=postgres`, leaving the legacy
`TELEMETRY_WRITE_MIRROR=off`:

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover enable --source .\data\telemetry.db --schema $env:TELEMETRY_POSTGRES_SCHEMA
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover status
```

On startup, the application and worker load `.env.postgres` after `.env`.
Explicit process environment variables take precedence. Restart the API and
worker after enabling so the PostgreSQL read and write backends take effect.
SQLite commits remain authoritative. PostgreSQL writes run in the background;
failures are counted and repaired by backfill, and never delay the worker's
SQLite transaction. If using a custom `--profile` path, set
`TELEMETRY_PROFILE_FILE` to that path in the process environment before startup.

When `TELEMETRY_READ_BACKEND=postgres`, PostgreSQL request-time query failures
return HTTP 503; the API does not fall back to SQLite.

## Rollback

Rollback does not connect to PostgreSQL and does not read, delete, or modify
SQLite. It writes the local profile to `read=sqlite`, `write=sqlite`, and
`mirror=off`.
**Rollback takes effect after restarting the API and worker.**

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover rollback
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover status
```

## Limitations

- SQLite and PostgreSQL are written asynchronously in PostgreSQL write-through
  mode. SQLite remains authoritative; a PostgreSQL commit can lag a successful
  SQLite commit.
- Deletes are not mirrored. A backfill upserts current rows but does not remove
  PostgreSQL-only rows, so a delete or extra PostgreSQL row can make parity
  fail until it is reconciled separately.
- Writes from one SQLite transaction are applied together in one PostgreSQL
  transaction. Independently committed writes are not globally serialized
  across processes.
- The write queue is bounded. Queue saturation or PostgreSQL failures are
  counted; the SQLite copy is retained and a backfill repairs missed/stale
  rows once PostgreSQL is available.
- The app's 16-table persisted layout consists of its 15 runtime tables and
  optional `simulation_mode_metadata`. Stage 1 copies tables present in the
  selected SQLite source; the superseded 27-table design is not applied.
