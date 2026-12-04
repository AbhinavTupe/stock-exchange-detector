# PostgreSQL cutover

PostgreSQL is an optional read backend and write target. Defaults remain
`TELEMETRY_READ_BACKEND=sqlite`, `TELEMETRY_WRITE_MIRROR=off`, and
`TELEMETRY_WRITE_BACKEND=sqlite`. The existing `postgres` write-backend value
is SQLite-first asynchronous write-through. The distinct opt-in
`postgres-primary` mode commits PostgreSQL first and uses a durable local
SQLite outbox during PostgreSQL outages. Neither mode changes the application's
existing 16-table schema or applies the superseded 27-table proposal.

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
`TELEMETRY_WRITE_BACKEND=postgres-primary`, leaving the legacy
`TELEMETRY_WRITE_MIRROR=off`:

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover enable --source .\data\telemetry.db --schema $env:TELEMETRY_POSTGRES_SCHEMA
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover status
```

On startup, the application and worker load `.env.postgres` after `.env`.
Explicit process environment variables take precedence. Restart the API and
worker after enabling so the PostgreSQL read and write backends take effect.
Primary mode applies each logical transaction in PostgreSQL before committing
SQLite. PostgreSQL outages fall back to SQLite with durable outbox records;
the background drainer retries them in order. PostgreSQL commit followed by a
failed SQLite commit or process crash can temporarily leave SQLite behind;
repair is attempted from PostgreSQL and reported rather than hidden. This is
not a distributed transaction. See the [primary-mode design and failure
matrix](POSTGRESQL_PRIMARY_SYNC_DESIGN.md). If using a custom `--profile` path, set
`TELEMETRY_PROFILE_FILE` to that path in the process environment before startup.

When `TELEMETRY_READ_BACKEND=postgres`, PostgreSQL request-time query failures
return HTTP 503; the API does not fall back to SQLite.

## Rollback

Rollback does not connect to PostgreSQL and does not read, delete, or modify
SQLite. It writes the local profile to `read=sqlite`, `write=sqlite`, and
`mirror=off`, then reports the source database's pending primary outbox depth.
Pending records remain in SQLite for a later enable/recovery; rollback does not
silently discard or drain them.
**Rollback takes effect after restarting the API and worker.**

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover rollback
.\.venv\Scripts\python.exe -m telemetry.postgres_cutover status
```

## Limitations

- The legacy `write=postgres` mode is asynchronous and SQLite-first. In
  `write=postgres-primary`, PostgreSQL commits first for a normal transaction,
  but PostgreSQL and SQLite are not covered by one distributed transaction.
  A crash after PostgreSQL commit can leave SQLite stale until recovery.
- Deletes are not mirrored. A backfill upserts current rows but does not remove
  PostgreSQL-only rows, so a delete or extra PostgreSQL row can make parity
  fail until it is reconciled separately.
- Writes from one SQLite transaction are applied together in one PostgreSQL
  transaction. Independently committed writes are not globally serialized
  across processes.
- Primary-mode outages are recorded in a bounded SQLite outbox. At its entry
  cap, queued keys coalesce into a full-resync marker; resync converges current
  row state but does not preserve every intermediate update. Health exposes
  the outbox depth and degraded status.
- The local Compose acceptance target for added write p99 is below 25 ms.
  A 2026-12-03 throwaway Compose run measured 10 warmed primary writes at
  p50=15.406 ms/p99=26.969 ms versus a 10-write SQLite baseline at
  p50=4.287 ms/p99=6.972 ms (added p99=19.997 ms). This small local sample met
  the target; it is not a production latency guarantee. See the run details in
  [the demo script](DEMO_SCRIPT.md).
- The app's 16-table persisted layout consists of its 15 runtime tables and
  optional `simulation_mode_metadata`. Stage 1 copies tables present in the
  selected SQLite source; the superseded 27-table design is not applied.
