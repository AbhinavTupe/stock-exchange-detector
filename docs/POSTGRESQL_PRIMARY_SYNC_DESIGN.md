# PostgreSQL-primary synchronous write mode

## Scope and defaults

This opt-in mode is selected with
`TELEMETRY_WRITE_BACKEND=postgres-primary`. Existing defaults remain
`TELEMETRY_READ_BACKEND=sqlite`, `TELEMETRY_WRITE_BACKEND=sqlite`, and
`TELEMETRY_WRITE_MIRROR=off`. The existing `postgres` write-backend value
continues to mean asynchronous SQLite-first write-through. The detector,
its configuration, reports, and the existing 16 application tables are not
changed.

The existing `sqlite_write_connection` remains the transaction boundary. In
primary mode, persistent SQLite triggers capture the primary keys of inserted
and updated application rows. The transaction identifier is held in the
outbox's reserved `id=0` context row; triggers append keys only while this
context is active. The context row is excluded from reported depth and replay.
The outbox table and triggers are installed only after primary mode is selected;
rollback removes the triggers. Deletes retain the existing write-through
limitation and are not replicated.

If there is no older outbox work, the connection reads the final versions of
the changed rows from its still-open SQLite transaction and upserts all
changed tables in one PostgreSQL transaction. PostgreSQL commit completes
before the application SQLite transaction is committed. A thread-local
asynchronous PostgreSQL connection is reused between writes. A PostgreSQL
transaction has a 500 ms end-to-end deadline (including connection and
commit); PostgreSQL statement and lock timeouts are also bounded. A timeout
whose commit outcome is uncertain is handled as a PostgreSQL failure and
replayed idempotently. If outbox work already exists, new changes are written
to SQLite/outbox and are not sent ahead of that work.

PostgreSQL replay uses the existing schema metadata and `ON CONFLICT` upsert
helper. Transactions are replayed in outbox order, as one PostgreSQL
transaction apiece. Row processing uses bounded batches; the outbox worker
retries errors with a delay and does not terminate on a PostgreSQL outage.
The outbox table is excluded from application-table copy and parity checks.
It is created only after primary mode is selected.

## Failure matrix

| Event | Required behavior |
| --- | --- |
| PostgreSQL is down or the 500 ms deadline expires before a confirmed commit | Commit the application transaction to SQLite with its captured row keys in the durable outbox. Return to the worker without waiting for a retry. Mark health degraded. The background drainer retries while the process remains alive. |
| PostgreSQL commit succeeds, then SQLite commit fails | Log and increment the local SQLite-commit-failure counter. Attempt to repair the affected SQLite rows from PostgreSQL; count and log a repair failure explicitly. PostgreSQL already has the transaction. |
| Process crashes between PostgreSQL and SQLite commits | PostgreSQL may contain the transaction while SQLite rolls it back. On the next primary-mode startup, if the outbox is empty, reconcile PostgreSQL rows into SQLite before accepting new writes. If reconciliation cannot reach PostgreSQL, retain SQLite availability and expose degraded health; the local copy may be stale until reconciliation succeeds. |
| PostgreSQL recovers with queued work | Drain transactions oldest-first, replaying idempotent upserts. Do not send newer transactions directly while older outbox work remains. Drain bounded work per pass and retain each entry unless its PostgreSQL transaction commits. |
| Outbox reaches its configured entry cap | Replace detailed queued keys with one durable full-resync marker. Further writes coalesce into that marker. On recovery, upsert the current SQLite snapshot in bounded row batches, then remove the marker only if no newer local write changed its generation. This bounds queue entries, not the size of the SQLite database or the time of a full resync. |
| SQLite itself cannot commit an outage write or outbox entry | The transaction fails explicitly; no claim is made that an uncommitted local write is durable. The worker's existing SQLite retry/error handling remains applicable. |

## Consistency guarantees and limits

- For a confirmed normal write, PostgreSQL commits before the corresponding
  SQLite commit. Sample rows and related alert/state rows observed in one
  `sqlite_write_connection` transaction are applied atomically in PostgreSQL.
- During a PostgreSQL outage, SQLite remains writable and accepted local
  transactions have durable outbox records, except when SQLite itself fails.
  Health reports the pending work as degraded.
- Once PostgreSQL is reachable and the drainer succeeds, queued upserts
  converge PostgreSQL toward the current SQLite rows. Upserts are idempotent;
  this is not a distributed transaction or exactly-once protocol.
- A PostgreSQL commit acknowledgment can be lost. In that case the same
  transaction may be replayed; idempotent keys make that safe for row state.
- A crash or local commit error after PostgreSQL commits can temporarily leave
  SQLite behind. The startup/exception repair path is best-effort and reports
  failures; there is no atomic commit across both databases.
- The full-resync cap path converges row state, not the history of intermediate
  updates. Deletes are not mirrored, and PostgreSQL-only rows are not removed.
- Independent processes are serialized by SQLite's writer lock only while
  their local transactions are open. There is no global distributed ordering
  guarantee beyond the durable order recorded in the selected SQLite file.
- Read selection is still explicit. When
  `TELEMETRY_READ_BACKEND=postgres`, supported API reads use PostgreSQL and
  report unavailable PostgreSQL rather than silently falling back to SQLite.
  Primary write mode alone does not change the read-backend default.

## Latency and operational status

The local Compose acceptance target is an added per-write p99 below 25 ms. A
throwaway Compose run on 2026-12-03 measured 10 SQLite baseline writes at
p50=4.287 ms/p99=6.972 ms and 10 warmed PostgreSQL-primary writes at
p50=15.406 ms/p99=26.969 ms: added p99=19.997 ms, meeting the target in this
small local sample. Five outage writes had p50=5.796 ms/p99=11.484 ms. These
are local measurements, not a production latency guarantee. The 500 ms
PostgreSQL deadline bounds the synchronous wait when the target is slow or
unavailable.

`/api/health` reports the selected write mode, durable outbox depth, and a
degraded flag. Pending outbox entries or a failed local-repair attempt are
degraded conditions. Rollback never requires PostgreSQL connectivity; it
switches the profile to SQLite and reports any outbox entries still pending.
