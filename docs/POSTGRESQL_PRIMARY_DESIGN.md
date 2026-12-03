# PostgreSQL write-through design (SQLite remains authoritative)

## Scope and defaults

This design adds opt-in PostgreSQL write-through for the application's
existing SQLite-derived layout, not the separate 27-table normalized proposal
in `POSTGRESQL_SCHEMA_DESIGN.md`. SQLite remains authoritative: the app commits
to SQLite first, then queues PostgreSQL writes asynchronously. The app has 15
runtime tables from `telemetry.storage.initialize_database`; accelerated
simulation adds the app-managed `simulation_mode_metadata` table, yielding
the 16-table layout.
Copy and backfill operate on the tables actually present in the selected
SQLite file.

`TELEMETRY_WRITE_BACKEND` accepts `sqlite` (default) or `postgres`, but
selecting `postgres` does not make PostgreSQL authoritative. Existing defaults
remain `TELEMETRY_READ_BACKEND=sqlite` and
`TELEMETRY_WRITE_MIRROR=off`. PostgreSQL reads continue to use the existing
read backend.

## Write path

All writes already flow through `sqlite_write_connection`. SQLite remains
authoritative and commits the application's logical transaction first.
When PostgreSQL write-through is enabled, the changed tables from that same
transaction are queued without waiting for PostgreSQL. The bounded background
writer upserts their current SQLite rows together in one PostgreSQL transaction, preserving
atomicity between related writes such as a sample and its alert state. Existing
copy, upsert, and backfill logic is reused; no 27-table migration is applied.

The worker's SQLite write path does not wait on PostgreSQL. PostgreSQL
connection and statement timeouts are bounded to one second; queue saturation
is counted as a failure. Any PostgreSQL write failure leaves the committed
SQLite copy intact, increments the failure count, and is repaired by running
the idempotent backfill after PostgreSQL is available.

## Limits

This is bounded asynchronous dual-write, not a distributed transaction: a
PostgreSQL commit can lag a successful SQLite commit. PostgreSQL is not a
durable fallback if SQLite itself fails. Deletes are not propagated by the
upsert path; ordering of independently committed writes is not globally
serialized across processes. Backfill repairs missing or stale rows but does
not delete PostgreSQL-only rows.
