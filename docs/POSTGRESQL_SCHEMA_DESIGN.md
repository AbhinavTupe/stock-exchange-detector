# Ariviti Stock Exchange — PostgreSQL 18 Schema Design

**Status:** Superseded, not used by the application. This is a proposed
normalized design; it is not deployed or SQL-validated. PostgreSQL write-mode
work uses the application's actual SQLite table layout as described in
[`POSTGRESQL_PRIMARY_DESIGN.md`](./POSTGRESQL_PRIMARY_DESIGN.md). A
separate one-way Stage 1 SQLite copy utility is documented in
[`POSTGRESQL_STAGE1_COPY.md`](./POSTGRESQL_STAGE1_COPY.md).
**Database:** `ariviti_stock_exchange`  
**Application role:** `ariviti_app`  
**Schemas:** `operational`, `reference`, `evaluation`

## 1. Scope and evidence

This design separates live operational data, approved historical reference data,
and offline evaluation data. Phase 11.18 Robust Statistical Detection is the only
active detector. Phase 11.10 and Isolation Forest are not included in the live
architecture. Existing SQLite databases and benchmark/demo files remain untouched archives;
the Stage 1 utility can create a separate raw PostgreSQL copy without applying
this normalized schema.

The source-defined SQLite DDL and Python code were inspected; the SQLite files
themselves were not queried. Items marked **Verified** below are source facts.
Items marked **Proposed** are PostgreSQL contracts for a future implementation,
not behavior already implemented by the application. Open product or operational
choices are **PENDING APPROVAL**.

### Verified source contracts

- `telemetry.storage.initialize_database` defines telemetry with a timestamp-only
  key, the synthetic `NSE_SIM` source label, CPU/RAM floating-point values constrained to
  0–100, nonnegative integer TPS, and JSON serialized workload context. The
  generator defines TPS as `int`, and produces `NSE_SIM` samples. Context is
  decoded as a mapping by the live detector and injection monitor.
- `save_sample_and_detection` inserts telemetry with `ON CONFLICT DO NOTHING`,
  then compares the existing payload and raises on a different payload at the
  same timestamp. The proposed composite stream key extends this contract for
  multiple streams.
- Phase 11.18 scores 60-second windows at 15-second steps, with robust-z
  threshold 4.0, 10-second persistence, pointwise cutoff 2.5, CPU/RAM scale
  floor 1.0, and TPS scale floor 150.0. Do not change these formulas or values.
- Reference selection matches session phase and local 15-minute slot. It
  requires complete, uncontaminated, trading-day buckets with no confirmed
  anomaly, structural invalidity, duplicate seconds, or injected samples,
  exactly 900 unique seconds and 100% coverage; each chosen bucket must contain
  900 samples. The code errors when fewer than seven references are available
  and chooses the most recent seven eligible buckets. Seven is a code minimum,
  not evidence of statistical sufficiency.
- The reference query currently contains `trading_date < '2026-11-06'`.
  PostgreSQL reference selection must use an explicit approved version and must
  not carry forward this cutoff.
- The live adapter persists one summary row per evaluation timestamp and metric.
  Its fields include window bounds, session/slot, sample count, readiness,
  status, direction, score, threshold, expected/actual values, longest
  abnormal run, detection latency, injection information, and explanation.
  Insufficient reference data is currently represented in those live rows.
- The Phase 11.18 scorer emits direction `HIGH` or `LOW`; score is the absolute
  robust z value; robust scale is the maximum of scaled MAD and the positive
  per-metric scale floor; threshold must be positive. Scored status is
  `HIGH_ANOMALY` or `LOW_ANOMALY` only when score meets threshold and the
  pointwise abnormal run reaches 10 seconds; otherwise it is `NORMAL`.
  The live adapter separately writes `INSUFFICIENT_DATA` when references are
  unavailable. That outcome belongs to an evaluation attempt, not a scored
  decision in the proposed model.
- The live adapter evaluates only when `evaluation_timestamp.second % 15 == 0`.
  This source check does not require `microsecond == 0`; a migration must not
  silently impose that stricter rule.
  Separately, `telemetry.worker` currently invokes the adapter only when
  `simulation_speed == 60`, a Phase 11.18 baseline path is available, and
  `sample.timestamp.second % 15 == 0`. Therefore the adapter's own cadence
  check is not the whole worker activation contract. The PostgreSQL runtime
  must preserve that invocation gate unless a separately approved product
  decision changes it.
  It selects the latest 60 telemetry rows whose timestamps are `<=` the
  evaluation timestamp, then requires exactly one-second spacing between
  adjacent selected rows. It records the first selected timestamp as
  `window_start_utc` and the supplied evaluation timestamp as `window_end_utc`
  and `evaluation_timestamp_utc`. The query is upper-bound inclusive (a row
  exactly at the endpoint may be selected); it does not explicitly query a
  half-open `[start,end)` interval and does not assert that the final selected
  sample timestamp equals the evaluation timestamp.
- The adapter also requires the endpoint and every selected sample to belong
  to the same computed session phase and local 15-minute slot. It rejects a
  window crossing a phase/slot boundary and requires the window offset plus 60
  seconds not to exceed the 900-second slot. Preserve these source checks and
  endpoint cadence; do not silently substitute different boundary semantics.
  The current SQLite query has no stream predicate because the source store is
  single-stream. The PostgreSQL implementation must add
  `WHERE stream_id = evaluation_attempt.stream_id` before ordering/limiting so
  it never mixes streams; retain the same 60-row, inclusive upper-bound,
  adjacency, session, and slot checks.
- The legacy `/api/anomaly-events` contract describes grouped CPU diagnostic
  events. The metric-target injection API supports CPU/RAM/TPS, HIGH/LOW
  directions, and durations 1–1800 seconds; target values are finite, CPU/RAM
  are bounded 0–100, and TPS is a whole number 0–10000. The separate legacy
  CPU injection accepts duration 5–900 simulated seconds and deviation 5–30.
- The source market calendar records local date, trading-day flag, calendar
  source, and update time. The Phase 11.18 adapter computes opening,
  active-trading, and closing phases in `Asia/Kolkata`; the calendar table
  itself does not define exceptions or session hours.
- The Stage 1 copy utility uses psycopg; the SQLite-backed application does not
  use a PostgreSQL driver or connection pool.

## 2. Conventions and integrity rules

- Store event instants as `timestamptz`; store market-local dates as `date` and
  wall-clock slot starts as `time without time zone`, interpreted using the
  reference version's explicitly recorded IANA timezone.
- Use `double precision` for source floating-point measurements/scores and
  `bigint` for integer TPS and large sample counters. Use `integer` for bounded
  counts/durations and UUIDs for generated opaque identifiers. The source does
  not define a safe maximum TPS beyond the metric-injection API's 10000 target;
  no general telemetry maximum is proposed.
- Keep telemetry and reference samples wide: CPU, RAM, TPS, and JSONB workload
  context in one row. Keep Phase 11.18 decisions metric-normalized.
- A sample's identity is `(stream_id, sampled_at)`. On a concurrent duplicate,
  compare all payload fields in the same transaction: an identical payload is
  idempotent success; a different payload is rejected, never overwritten.
  `ON CONFLICT DO NOTHING` alone is not sufficient because it cannot establish
  payload equality.
- Use explicit PK/unique keys for every `ON CONFLICT` target. Never define a
  foreign key to a non-unique target. Composite relationships must include all
  identity columns, particularly stream and dataset identifiers.
- Column-by-column nullability is specified in §9. In particular, scored
  decision measurements are required; nullable composite-FK columns are
  intentional only where a non-scored attempt may lack a reference or injection
  (PostgreSQL MATCH SIMPLE then skips that composite FK). A SCORED-state check
  must require those fields to be non-NULL so the FK is enforced for scored
  attempts. Do not rely on CHECK expressions alone to reject NULL values.
- SQL checks cover row-local facts. Cross-row, lifecycle, eligibility, and
  status-consistency rules require constraints/triggers and transaction-safe
  application workflows as described below.
- Do not add partitioning or retention periods until expected data volume and
  retention requirements are documented and approved.

## 3. `operational` schema

`ariviti_app` owns operational reads and runtime writes but receives no schema
ownership, DDL, or evaluation-data privileges.

| Table | Columns, keys, constraints, indexes, relationships, and access |
|---|---|
| `telemetry_stream` | **Purpose:** registered producer identity. Columns: `stream_id text` PK, `stream_name text` UNIQUE, `source_label text`, `created_at timestamptz`, `enabled boolean`. Require nonempty identifiers. Add UNIQUE `(stream_id, source_label)` as the referenced composite key. App SELECT; controlled provisioning role writes. Each stream's registered label is authoritative; synthetic streams remain labelled `NSE_SIM`, but the schema does not force every possible stream to use that label. **PENDING APPROVAL:** stream naming/ownership and whether producers share stream IDs. |
| `telemetry_sample` | **Purpose:** wide operational telemetry. Columns: `stream_id text`, `sampled_at timestamptz`, `source_label text`, `cpu_pct double precision`, `ram_pct double precision`, `tps bigint`, `workload_context jsonb`, `ingested_at timestamptz`. PK `(stream_id, sampled_at)`; composite FK `(stream_id, source_label)` to `telemetry_stream`; this guarantees a sample label matches its registered stream without inventing a global label restriction. Require CPU/RAM in [0,100], TPS >= 0, and JSON object context. Index `(stream_id, sampled_at DESC)`. App SELECT/INSERT; no UPDATE/DELETE. Conflict handling follows the payload comparison rule above. |
| `market_schedule_version` | **Purpose:** versioned schedule rules, distinct from trading-day facts. Columns: `schedule_version_id text` PK, timezone name, source/authority description, created/approved timestamps and lifecycle state. Lifecycle: DRAFT→APPROVED→RETIRED. Schedule intervals may be inserted/updated/deleted only while DRAFT; APPROVED and RETIRED content is immutable. Approval is performed by a controlled calendar publisher after validation of the version's declared interval records; authority and validation criteria remain **PENDING APPROVAL**. |
| `market_calendar` | **Purpose:** one date's trading-day status and applicable schedule. Columns: `local_date date` PK, `is_trading_day boolean`, `calendar_source text`, `schedule_version_id text`, `updated_at timestamptz`. UNIQUE `(local_date, schedule_version_id)` as a referenced composite key; FK schedule version. A trigger/function locks the referenced schedule version and permits date references only when it is APPROVED; updates must obey the same check. Index `(is_trading_day, local_date)`. App SELECT; calendar publisher writes. Source has no schedule-version column today, so this is a proposed contract; source authority and exceptional-day policy remain pending. |
| `market_session` | **Purpose:** intervals for a schedule version and local date. Columns: `schedule_version_id text`, `local_date date`, `session_phase text`, `interval_no integer`, `opens_at timestamptz`, `closes_at timestamptz`. PK `(schedule_version_id, local_date, session_phase, interval_no)`; FK to `market_schedule_version`; composite FK `(local_date, schedule_version_id)` to `market_calendar`, preferably `DEFERRABLE INITIALLY DEFERRED` so a publisher transaction can insert the draft intervals, approve the version, and publish its calendar date atomically. Interval number positive; close > open; phase in opening/active_trading/closing. The key permits multiple intervals for a phase on a special session without assuming such sessions exist. Index `(schedule_version_id, session_phase, opens_at)`. Calendar FK ensures an interval belongs to the exact version assigned to that date. Actual intervals and schedule authority are **PENDING APPROVAL**. |
| `detector_readiness` | **Purpose:** current readiness by stream/reference/session/slot. Columns: stream, `reference_version_id uuid`, phase, local slot, state, eligible bucket count, checked time, explanation. PK `(stream_id, reference_version_id, session_phase, slot_start_local)`; FKs stream and reference version. Persist `BASELINE_READY` or `INSUFFICIENT_DATA`, matching the live store; `WARMING_UP` may be retained only if required by the future worker. The API's outward `READY` status is a presentation mapping. Index by reference version/session/slot. A trigger or guarded access function must reject a non-APPROVED version. App SELECT/INSERT/UPDATE. |
| `evaluation_attempt` | **Purpose:** durable event-time attempt history, distinct from readiness and scored results. Columns: `attempt_id uuid` PK, `stream_id`, `evaluation_at`, `scorer_version`, `attempt_number`, optional `reference_version_id`, optional phase/slot for endpoints with no valid session, optional `injection_id`, `status`, claim/lease fields, retry-limit snapshot, start/end times, outcome reason, and optional terminal-resolution audit. UNIQUE `(stream_id, evaluation_at, scorer_version, attempt_number)` and `(attempt_id, reference_version_id, session_phase, slot_start_local, evaluation_at)`; FKs stream, optional reference version, and optional `(injection_id,stream_id)` to injection. Statuses `STARTED`, `SCORED`, `SKIPPED`, `FAILED`, `INSUFFICIENT_DATA`. Partial unique indexes allow only one STARTED and at most one terminal SCORED/SKIPPED attempt for an endpoint/scorer/stream. See §3.1 for endpoint enumeration, claims, retries, terminal outcomes, and checkpoint behavior. Runtime attempt creation/transitions occur only through controlled claim/finalization routines; no direct status DML. |
| `phase11_18_decision` | **Purpose:** metric-normalized scored summary. Columns: `attempt_id uuid`, metric, reference version, window start/end, phase/slot, sample count, status, direction, target/expected mean, robust scale and score, threshold, longest pointwise abnormal run, required persistence, optional detection latency, explanation, decision time. PK `(attempt_id, metric)`; UNIQUE `(attempt_id, metric, reference_version_id, session_phase, slot_start_local)` for provenance FKs; composite FK `(attempt_id, reference_version_id, session_phase, slot_start_local, window_end)` to the attempt's matching UNIQUE key, which binds decision endpoint and evaluation endpoint. Do not duplicate `stream_id` or `injection_id` on this table: stream is determined by the attempt, and optional injection attribution is stored on the attempt with a composite FK to `(injection_id,stream_id)`. Metric in cpu/ram/tps; scored status in NORMAL/HIGH_ANOMALY/LOW_ANOMALY; direction HIGH/LOW; score >= 0; robust scale > 0 under the configured positive scale floors; threshold > 0; window duration is 60 selected samples, persistence 10s. These values are emitted by the scorer; `INSUFFICIENT_DATA`, `SKIPPED`, and `FAILED` are not decision statuses. Preserve source window fields: `window_start` is the first of the 60 selected one-second sample timestamps; `window_end` is the supplied evaluation endpoint, and `evaluation_at` is that same endpoint. Membership is upper-bound inclusive (`sampled_at <= evaluation_at`) with no explicit half-open lower/upper range; selected samples are consecutive one-second observations. Do not add a check that `window_end - window_start = 60 seconds`. The migration checks that direction agrees with the sign of `target_mean - expected_mean` and that score agrees with `abs((target_mean - expected_mean) / robust_scale)` within floating-point tolerance. These checks enforce internal result consistency; they do not independently recompute the means, scale, or pointwise run from telemetry/reference samples. Runtime receives SELECT only; decision rows are inserted atomically through the finalization routine. The live source persists expected and actual values; robust scale is emitted by the scorer, but separate raw MAD is not persisted. |
| `decision_reference_bucket` | **Purpose:** immutable provenance of the exact selected reference members. Columns: `attempt_id`, metric, reference version, phase, slot, ordinal, bucket start. PK `(attempt_id, metric, ordinal)`; composite FK `(attempt_id, metric, reference_version_id, session_phase, slot_start_local)` to the matching UNIQUE key on `phase11_18_decision`; composite FK `(reference_version_id, session_phase, slot_start_local, ordinal, bucket_start)` to an identically ordered UNIQUE key on `reference.selected_bucket`. Ordinal constrained to 1–7; PK prevents duplicate ordinal membership per metric decision and the selected-bucket FK prevents duplicate/cross-slot membership. Runtime receives SELECT only; provenance rows are inserted atomically through the finalization routine. |
| `evaluator_checkpoint` | **Purpose:** monotonic event-time cursor per `(stream_id, scorer_version)`. Columns: stream, scorer version, bootstrap endpoint, nullable last processed endpoint, update time. PK `(stream_id, scorer_version)`; FK stream. `bootstrap_endpoint_at` freezes the first due endpoint chosen when the stream/scorer is initialized; `last_processed_endpoint_at` starts NULL and advances only under §3.1. Runtime checkpoint changes occur only through controlled claim/finalization routines. |
| `anomaly_event` | **Purpose:** optional grouped Phase 11.18 events for a future versioned API. Columns: event UUID PK, stream, metric, status, start/last/close times, severity, peak score, explanation. FK stream; metric/status checks; close cannot precede start. Index `(stream_id, started_at DESC)` and `(status, last_detected_at DESC)`. App SELECT/INSERT/UPDATE under an event lifecycle. This is not equivalent to the legacy CPU diagnostic event table; keep legacy API compatibility until dashboard and other consumers migrate. |
| `injection` | **Purpose:** common injection lifecycle for legacy CPU and metric-target operations. Columns: UUID `injection_id` PK, `stream_id`, kind, status, requested/scheduled/start/stop/expiry timestamps, requested and actual duration, sample counters, first/last sample, error. Add UNIQUE `(injection_id, stream_id)` and FK stream; this key lets attempt injection attribution and sample tracking prove stream identity. Status check; nonnegative counts/duration; index `(stream_id, requested_at DESC)` plus partial index for pending/active. Store legacy CPU duration/deviation limits (5–900 simulated seconds and 5–30%) separately from metric-target limits (1–1800 seconds); do not apply one route's limits to the other. App SELECT/INSERT/UPDATE. **PENDING APPROVAL:** how a stream is assigned to a legacy injection, since the current singleton CPU injection record has no stream column. |
| `injection_target` | **Purpose:** normalized per-metric target. Columns: injection UUID, metric, direction, numeric target. PK `(injection_id, metric)`; FK injection; metric cpu/ram/tps; direction HIGH/LOW. Metric-target API currently enforces CPU/RAM 0–100 and integer TPS 0–10000; use metric-specific checks, including whole-number TPS. App SELECT/INSERT/UPDATE. |
| `injection_sample` | **Purpose:** exact telemetry samples attributed to an injection. Columns: injection UUID, stream ID, sampled timestamp, metric. PK `(injection_id, stream_id, sampled_at, metric)`; FK `(injection_id, stream_id)` to the matching UNIQUE key on `injection`; FK `(injection_id, metric)` to `injection_target`; FK `(stream_id, sampled_at)` to `telemetry_sample`. The first FK prevents associating an injection with telemetry from a different stream; the remaining FKs preserve target and sample validity. Index `(stream_id, sampled_at)`. App SELECT/INSERT. Existing monitor also derives injection provenance from JSON context; transition to explicit rows must preserve current API results. |

### Market schedule lifecycle and concurrency

Only APPROVED schedule versions may be newly referenced by a calendar date.
The calendar insert/update path, schedule approval/retirement path, and
schedule-interval child mutation path lock the same schedule-version row with
`SELECT ... FOR UPDATE`. The calendar path verifies APPROVED status; the child
path allows writes only while DRAFT. Approval validates the draft's declared
interval records before transitioning DRAFT→APPROVED; after approval, both the
version's schedule-defining fields and its interval children are immutable.
Retirement is an explicit APPROVED→RETIRED transition and does not rewrite
historical calendar rows. The shared lock serializes calendar binding against
approval or retirement and prevents child mutation from racing approval. These
checks must be implemented with triggers or a controlled publisher function,
not only application comments.

The controlled publisher uses one transaction with this exact order:

1. Insert the schedule version in DRAFT and insert all `market_session` interval
   rows. The interval rows' composite FK
   `(local_date, schedule_version_id) -> market_calendar(local_date,
   schedule_version_id)` must be `DEFERRABLE INITIALLY DEFERRED`; the session
   rows also have an immediate FK to the DRAFT schedule version.
2. In a separate SQL command within that transaction, lock the schedule-version
   row `FOR UPDATE`; then, in a subsequent command (fresh READ COMMITTED
   snapshot), validate the complete interval set and transition DRAFT to
   APPROVED. The status trigger accepts only that transition. Child triggers
   require DRAFT while holding the same parent lock, so no child modification
   can race after validation.
3. Insert the `market_calendar` date row(s), each pointing to that now-APPROVED
   version. A calendar trigger locks the schedule-version row `FOR UPDATE` and
   checks APPROVED. Acquire a transaction-level advisory lock per `local_date`
   before inserting to serialize publishers competing for the same calendar
   date; the calendar PK remains the final uniqueness guard. The deferred
   session-to-calendar FK is checked at COMMIT.
4. Commit. The session rows, approval transition, and calendar rows become
   visible together. Any validation, FK, uniqueness, lock-timeout, or other
   transaction failure rolls back the DRAFT version and every row inserted by
   this publication. No date can reference a DRAFT version, and no committed
   session row can lack its matching date/version calendar row.

Retirement is a later explicit APPROVED→RETIRED transaction. It locks the
version row and therefore serializes against calendar binding; existing
calendar/session history remains immutable and may refer to a now-retired
version, while new calendar bindings require APPROVED. The advisory-lock key
encoding and retry behavior on a date-level uniqueness conflict are
implementation details to validate in PostgreSQL. No exchange hours, holiday
rules, schedule authority, or required number of intervals is inferred here.

### 3.1 Attempt, checkpoint, retry, and finalization protocol

**Identity and due endpoints (proposed application contract):**

- `evaluator_checkpoint` is keyed by `(stream_id, scorer_version)`. Its
  `bootstrap_endpoint_at` is set once to the first recorded telemetry endpoint
  for that stream satisfying the source cadence while the preserved worker
  activation gate is enabled (simulation speed 60 and baseline available). Do
  not create the checkpoint row until such an endpoint exists; before then the
  worker waits for qualifying telemetry. `last_processed_endpoint_at` is
  initially NULL. The next candidate endpoints are recorded stream samples
  strictly after the last processed endpoint (or at/after bootstrap initially)
  for which `EXTRACT(SECOND FROM sampled_at)::integer % 15 = 0`, ordered by
  event time and bounded by the committed telemetry horizon.
- Under the current worker activation gate (`simulation_speed == 60` and a
  Phase 11.18 baseline is available), this mirrors the source worker invoking
  the evaluator when `evaluation_timestamp.second % 15 == 0` (the worker's
  value is named `timestamp`). Microseconds are preserved; the
  source does not require them to be zero. If a candidate exists but its
  window is unavailable or invalid, record an explicit terminal `SKIPPED`
  attempt with a mandatory reason. The source currently returns without
  persisting these skips; durable skip recording is a proposed migration
  contract.
- Before scoring an endpoint, query only that attempt's stream:
  `WHERE stream_id = attempt.stream_id AND sampled_at <= evaluation_at`,
  order descending, limit 60, then reverse to ascending order. Require 60
  selected rows and exactly one second between adjacent timestamps. Preserve
  the endpoint-inclusive upper bound and the source phase/slot checks for the
  endpoint and every sample, including the 900-second slot boundary condition.
  Never pool samples across streams.
- The source supplies `evaluation_at`; `window_start` is the first selected
  sample timestamp; `window_end` and `evaluation_at` are the supplied endpoint.
  Do not reinterpret this as a half-open interval or require the last sample
  timestamp to equal the endpoint.

**Attempt identity and retry rules:**

- The idempotency identity for the logical endpoint is
  `(stream_id, evaluation_at, scorer_version)`. Attempt history uses
  `attempt_number` starting at 1 and UNIQUE
  `(stream_id, evaluation_at, scorer_version, attempt_number)`.
  The checkpoint row also records a frozen `bootstrap_endpoint_at`; initialize
  it under a row lock from the earliest already-persisted stream sample that
  satisfies the cadence, or from the first subsequently inserted qualifying
  sample if none exists. The exact bootstrap choice is persisted once and never
  recomputed after processing begins.
- Add a partial UNIQUE index on `(stream_id, evaluation_at, scorer_version)`
  WHERE status = `STARTED` (one in-flight attempt) and another partial UNIQUE
  index for statuses `SCORED` or terminal `SKIPPED` (at most one terminal
  outcome). A retry is a new row/`attempt_id`, with the next attempt number;
  it never overwrites prior attempts. `phase11_18_decision` keys by
  `(attempt_id, metric)` and cannot duplicate within the attempt. The terminal
  partial unique index prevents a second successful scored result for the same
  logical endpoint, even if a worker retries after a lost response.
- Every `SKIPPED` row is terminal and requires a nonempty `outcome_reason` plus
  a non-NULL `skip_resolution_kind` (`POLICY_TERMINAL_SKIP` or
  `OPERATOR_TERMINAL_SKIP`). Ordinary terminal skips require no operator audit
  fields; an exhausted-retry operator skip also requires actor, timestamp, and
  resolution reason. There is no nonterminal SKIPPED status: a condition that
  can be retried is represented as FAILED or INSUFFICIENT_DATA with a reason.
- `FAILED` requires a reason, does not advance the checkpoint, and can be
  retried with a new attempt number up to the configured per-endpoint limit.
  `INSUFFICIENT_DATA` is distinct from failure and also does not advance the
  checkpoint; it may be retried after a suitable approved reference version
  becomes available, subject to the same attempt limit.
- The retry limit must be snapshotted on each attempt as a positive integer so
  an in-flight endpoint's policy cannot change retroactively. Its configured
  value is **PENDING APPROVAL**. When the automatic attempt limit is exhausted,
  leave the checkpoint blocked. An authorized operator may resolve the
  endpoint by inserting a new terminal `SKIPPED` attempt with
  `resolution_kind = 'OPERATOR_TERMINAL_SKIP'`, non-NULL actor, resolution
  timestamp, and nonempty reason. Preserve all prior FAILED attempts. This
  explicit audit record is the only non-scored way an exhausted endpoint may
  advance.

**Claiming, locking, and checkpoint advancement:**

1. A worker begins a short claim transaction, locks the checkpoint row with
   `SELECT ... FOR UPDATE`, and selects the earliest due endpoint after the
   checkpoint (or bootstrap). It does not claim a later endpoint while an
   earlier endpoint is unresolved. The due endpoint query is stream-scoped and
   uses the source timestamp-second modulo predicate. At most one STARTED
   attempt per `(stream_id, scorer_version)` is permitted by a partial unique
   index; the checkpoint lock and unique index serialize concurrent workers.
2. The worker inserts a STARTED attempt with a unique next attempt number,
   worker/claim identity, and lease expiry, then commits the claim. Claim
   identity is a fresh UUID token stored with the worker identifier; the token
   is checked at finalization. Scoring
   occurs outside this claim transaction.
3. Finalization starts a new transaction, locks checkpoint and attempt rows,
   verifies the attempt is still STARTED, the claim identity/lease is valid,
   and the endpoint is still the earliest unresolved due endpoint.
4. SCORED and explicitly terminal SKIPPED are the only outcomes that advance
   `last_processed_endpoint_at`; advancement is monotonic. FAILED and
   INSUFFICIENT_DATA do not advance. Later endpoints cannot pass a blocked
   earlier endpoint.
5. Attempt outcome, all decision/provenance inserts (for SCORED), and
   checkpoint advancement commit atomically. Any validation or SQL error
   rolls back all finalization writes, leaving the endpoint retryable and the
   checkpoint unchanged.
6. To keep checkpoint advancement monotonic and contiguous, finalization may
   advance only from the current `last_processed_endpoint_at` to the earliest
   due endpoint selected by the claim protocol. It must not skip over any
   earlier endpoint lacking a terminal SCORED or explicitly terminal SKIPPED
   attempt.

**Crash and recovery behavior:**

- Crash before the claim commits: no claim exists; the next worker rediscovers
  the endpoint.
- Crash after claim commit but before finalization: the STARTED lease expires;
  a recovery worker locks it, records it as FAILED with a lease-expiry reason,
  and creates the next numbered attempt. A stale worker cannot finalize after
  the claim has expired or been superseded.
- Crash during finalization: PostgreSQL rolls back the transaction; neither
  partial decisions nor a checkpoint advance survive. After lease expiry,
  normal retry applies.
- Crash after finalization commit but before acknowledgment: the durable
  terminal attempt and checkpoint are both present. A duplicate request finds
  the terminal endpoint and returns/reports its existing outcome; it does not
  write duplicate decisions.
- If all configured attempts end FAILED or INSUFFICIENT_DATA, no automatic
  advancement occurs. The endpoint remains visible as the earliest unresolved
  endpoint until an operator records the audited terminal SKIPPED resolution
  described above. A retry limit is required configuration; its value is
  **PENDING APPROVAL** and must be fixed before deployment.
- Late telemetry with timestamps at or before an already processed endpoint
  must not silently alter an existing decision. The proposed safe behavior is
  to reject or quarantine the late write; audited re-evaluation under a new
  scorer version is an alternative requiring **PENDING APPROVAL**. The current
  worker processes generated samples sequentially; multi-writer/out-of-order
  ingestion is a new contract.
- The migration enforces rejection on new telemetry inserts: the insert guard
  locks the stream row and that stream's checkpoint rows before checking the
  frozen bootstrap/processed cursor. Checkpoint initialization takes an
  exclusive lock on the stream row, so an insert cannot race the initial
  bootstrap choice. An identical duplicate remains idempotent and is still
  checked against every payload field; it does not rewrite a processed sample.
  Telemetry sample updates and deletes are rejected to preserve append-only
  history.

### Attempt/decision consistency and atomic scored finalization

A decision must reference an attempt whose final status is `SCORED`; attempts
with `SKIPPED`, `FAILED`, or `INSUFFICIENT_DATA` status must have no decisions.
The five-column FK from decision `(attempt_id, reference_version_id,
session_phase, slot_start_local, window_end)` to the attempt's exact UNIQUE key
`(attempt_id, reference_version_id, session_phase, slot_start_local,
evaluation_at)` guarantees that attempt, reference version, phase, slot, and
evaluation endpoint agree. `stream_id` is not duplicated on a decision; its
stream is the attempt's stream. Optional injection attribution is stored once
on the attempt and constrained by
`FOREIGN KEY (injection_id, stream_id) REFERENCES operational.injection
(injection_id, stream_id)`. With default MATCH SIMPLE, a NULL `injection_id`
intentionally means no injection attribution; a non-NULL ID must match the
same stream.

The decision's UNIQUE key
`(attempt_id, metric, reference_version_id, session_phase, slot_start_local)`
is the exact target of the provenance FK. The selected membership target must
have UNIQUE
`(reference_version_id, session_phase, slot_start_local, ordinal, bucket_start)`.
Thus every provenance row must match its decision and the same approved
reference version, metric, phase, slot, ordinal, and bucket; the PK prevents
duplicate ordinals within a metric decision.

Before setting an attempt to SCORED, a controlled finalization procedure or
deferred constraint trigger must, in one transaction:

1. Lock the attempt, checkpoint, and reference-version rows in a consistent
   order; require the attempt STARTED and reference APPROVED.
2. Require exactly three decisions, one each for CPU, RAM, and TPS, and no
   other metric.
3. Require exactly seven provenance rows for each decision, with ordinals
   1 through 7, all distinct selected members of that same version/phase/slot.
4. Require the total provenance count for the attempt to be exactly 21, with
   no extra records and no mismatched attempt/reference/metric/phase/slot.
5. Validate every selected bucket still belongs to the immutable approved
   version and was eligible at approval. Then update attempt status to SCORED
   and checkpoint in the same transaction.

If any per-metric count, total count, FK, status, or eligibility check fails,
roll back all decision rows, provenance rows, attempt status changes, and
checkpoint advancement. There is no committed partial scored result. The
source loops over all three metrics; partial scoring is not supported by this
initial design.

## 4. `reference` schema

Reference data lifecycle is `DRAFT → APPROVED → RETIRED`. A separate controlled
publishing role creates and validates datasets. The live application receives
read access only through an approved-version view or guarded read function; it
must not select DRAFT or RETIRED versions. It cannot change or delete version
data, membership, or lifecycle state.

| Table | Columns, keys, constraints, indexes, relationships, and access |
|---|---|
| `dataset_version` | **Purpose:** version and provenance manifest. Columns: UUID PK, unique name, lifecycle status, source/generator version, parameters JSONB, timezone, calendar version, created/approved/retired times, content hash. Status check; lifecycle timestamps consistent with state. Only DRAFT→APPROVED→RETIRED transitions; approved/retired content immutable. Publisher controls lifecycle. |
| `dataset_slot` | **Purpose:** all session-phase/local-slot combinations promised by a version. Columns: version UUID, phase, local slot start. PK `(reference_version_id, session_phase, slot_start_local)`; FK version; phase check. Every declared slot must have exactly seven selected eligible buckets before approval. Publisher writes only while parent is DRAFT. |
| `telemetry_sample` | **Purpose:** versioned wide historical sample. Columns: version, `sampled_at timestamptz`, source label, CPU/RAM double precision, TPS bigint, workload JSONB. PK `(reference_version_id, sampled_at)`; FK version; same value/context checks as operational telemetry. Index `(reference_version_id, sampled_at)`. Publisher may mutate only while DRAFT. |
| `bucket_15m` | **Purpose:** quality/provenance record for each source bucket. Columns: version, bucket start/end, trading date, phase/slot, `data_origin`, sample and unique-second counts, expected count, coverage, invalid/duplicate/structural/injected counts, completeness/contamination/trading-day/anomalous flags, aggregation time, and source provenance. PK `(reference_version_id, bucket_start)`; unique `(reference_version_id, bucket_start, session_phase, slot_start_local)` for composite membership FKs; 15-minute duration; nonnegative counts; expected count 900; coverage [0,100]. Candidate index on version/phase/slot/date, filtered to clean complete trading-day buckets. Publisher writes only while DRAFT. |
| `bucket_sample` | **Purpose:** explicit sample-to-bucket provenance. Columns: version, bucket start, sample timestamp. PK `(reference_version_id, bucket_start, sampled_at)`; additionally UNIQUE `(reference_version_id, sampled_at)` prevents the same historical sample being assigned to multiple buckets in that version. FKs `(reference_version_id,bucket_start)` to bucket and `(reference_version_id,sampled_at)` to versioned sample. Approval validation confirms exactly 900 distinct samples with timestamps in the bucket's half-open 15-minute interval, 900 unique seconds and 100% coverage. Publisher writes only while DRAFT. |
| `selected_bucket` | **Purpose:** reproducible selected reference set. Columns: version, phase, local slot, ordinal, bucket start. PK `(reference_version_id, session_phase, slot_start_local, ordinal)`; UNIQUE `(reference_version_id, session_phase, slot_start_local, bucket_start)` and `(reference_version_id, session_phase, slot_start_local, ordinal, bucket_start)`; FK slot and composite FK to bucket on version/start/phase/slot. Ordinal 1–7 means each slot has at most seven selected rows, and approval validation requires all seven ordinals (therefore exactly seven distinct buckets) for every declared slot. Publisher writes only while DRAFT. |

Eligibility is checked during approval against the source contract: correct
version and phase/slot, trading date, complete 900-sample bucket, 900 unique
seconds, 100% coverage, no contamination, no confirmed anomaly, no structural
invalidity, no duplicate seconds, no injected samples, and exactly 900
distinct, correctly assigned sample timestamps in the bucket interval. Do not
trust a caller-supplied “eligible” flag without validating the underlying
records.

### Lifecycle concurrency and enforcement

Use database triggers or a controlled publication function, not comments alone:

1. A child INSERT/UPDATE/DELETE trigger locks its parent version row with
   `SELECT ... FOR UPDATE`, then requires `DRAFT`. UPDATE locks and validates
   both OLD and NEW version rows in deterministic ID order. DELETE validates
   OLD. This serializes changes against approval.
2. The approval function first locks the parent row in its own SQL command,
   then validates every declared slot and all seven selected bucket records per
   slot, bucket quality fields, all 900 sample memberships per bucket,
   distinct sample membership, phase/slot identity and timestamps in a
   subsequent command with a fresh READ COMMITTED snapshot. It then performs
   only DRAFT→APPROVED while retaining the lock. A child mutation that acquired
   the lock first commits before validation's snapshot; one that arrives later
   waits and then fails because the version is APPROVED. Any failed validation
   rolls back the status change and leaves the version DRAFT.
3. A version trigger allows only DRAFT→APPROVED and APPROVED→RETIRED; no other
   state updates or deletion of approved/retired versions. Once approved,
   version content and child rows are immutable; retirement changes lifecycle
   metadata only.
4. Readiness and decision writes must validate that the recorded reference
   version is APPROVED at the time of scoring. A plain FK proves existence, not
   lifecycle status; use a guarded function/trigger and approved-only read
   surface.

Seven eligible buckets are the current code minimum, not a statistical
adequacy guarantee. Reference source, generator, approval evidence, drift
checks, and any larger sample policy require review and approval.

## 5. `evaluation` schema

`ariviti_app` receives neither `USAGE` on `evaluation` nor privileges on any
evaluation object. Offline users use a separate least-privilege role.

| Table | Columns, keys, constraints, indexes, relationships, and access |
|---|---|
| `dataset` | Dataset UUID PK, unique name, source kind, metadata JSONB, creation time, content hash. Offline owner/runner access only. |
| `bucket` | Dataset UUID, bucket start/end, trading date, phase/slot. PK `(dataset_id, bucket_start)`; FK dataset; interval/phase checks; this exact PK is the target for dataset-scoped label, split, and result FKs. Index `(dataset_id, trading_date, bucket_start)`. |
| `incident` | Dataset UUID, incident UUID, metric, scenario/severity/direction, start/end, duration, magnitude, metadata JSONB. PK `(dataset_id, incident_id)`; FK dataset; interval, duration and metric checks. |
| `label` | Dataset UUID, bucket start, metric, anomaly boolean, optional incident UUID, label source. PK `(dataset_id, bucket_start, metric)`; composite FKs to bucket and incident in the same dataset. |
| `split_assignment` | Dataset UUID, bucket start, split name. PK `(dataset_id, bucket_start)`; FK bucket; split-name check; index `(dataset_id, split_name, bucket_start)`. |
| `detector_run` | Run UUID PK, dataset UUID, detector/scorer version, optional reference version, config JSONB, code hash and start/end times. FK dataset and optional reference. UNIQUE `(run_id, dataset_id)` supports result consistency. This is offline evaluation metadata, not activation of another operational detector. |
| `detector_result` | Run UUID, dataset UUID, bucket start, metric, status, score/threshold/latency/reason, optional trace JSONB. PK `(run_id, bucket_start, metric)`; composite FK `(run_id,dataset_id)` to run and `(dataset_id,bucket_start)` to bucket. The shared dataset ID prevents a result from combining a run from one dataset with a bucket from another. Index `(run_id, metric, status)`. Offline runner permissions only. |

All evaluation FK targets must have a matching PK or UNIQUE constraint with
exactly the referenced columns and compatible types. Evaluation labels and
split assignments must not be joined into live detector queries through the
application role.

## 6. Access model

| Role | Operational | Reference | Evaluation |
|---|---|---|---|
| Controlled database owner | Owns schema objects and performs DDL | Owns schema objects | Owns schema objects |
| `ariviti_app` | SELECT required runtime data; INSERT telemetry, injection markers, and permitted operational events; narrowly scoped UPDATE for readiness/events/injection lifecycle. Attempt claims, attempt transitions, decisions, provenance, and checkpoint changes only via controlled routine execution; no direct decision/provenance DML | SELECT only approved versions through guarded view/function; no DML or lifecycle operations | No schema usage or object access |
| Controlled reference publisher | No routine live writes | Create/validate DRAFT, approve/retire through controlled operation; no mutation after approval | No access by default |
| Offline evaluation role | No live write access by default | Read approved reference versions if needed | Authorized offline dataset/label/split/run/result access |
| `PUBLIC` | No privileges | No privileges | No privileges |

Role creation, ownership, grants, approved-only view/function security, and
default privileges must be reviewed before deployment. `ariviti_app` must not
own schema objects or inherit publisher/offline roles. Any `SECURITY DEFINER`
routine must use a fixed safe `search_path`, revoke execution from `PUBLIC`,
and grant only the needed operation to `ariviti_app`.

## 7. Source-to-design mapping

| Source-defined SQLite table or contract | Proposed PostgreSQL destination |
|---|---|
| `telemetry_samples` | `operational.telemetry_sample` with stream-aware composite identity |
| `market_calendar_dates` | `operational.market_calendar`; optional `market_session` is a proposed extension |
| `telemetry_buckets_15m` | `reference.bucket_15m` and `reference.bucket_sample` for newly generated, approved reference data |
| `phase11_18_live_decisions` | `operational.evaluation_attempt`, `phase11_18_decision`, and `decision_reference_bucket`; separates outcome from scored decision |
| Existing Phase 11.18 reference query | `reference.dataset_version`, slot, samples, buckets and selected membership; explicit version replaces date cutoff |
| `demo_injection_state` | `operational.injection` with legacy CPU parameters represented distinctly |
| `metric_demo_injections` | `operational.injection` plus `operational.injection_target` |
| Injection IDs in workload JSON | `operational.injection_sample` plus retained JSONB provenance during transition |
| Legacy `anomaly_events` | Compatibility adapter/view for `/api/anomaly-events`; do not reinterpret as Phase 11.18 events |
| Phase-labelled ground truth / offline results | `evaluation.dataset`, `bucket`, `incident`, `label`, `split_assignment`, `detector_run`, `detector_result` |
| Legacy detector state and experimental detector tables | Not part of active operational schema; archived/evaluation tooling remains separate |

## 8. Pending decisions and acceptance checks

The following are **PENDING APPROVAL**:

1. Stream identity, lifecycle, producer ownership, and multiple-writer policy.
2. The numeric retry limit, lease duration, late-arriving telemetry disposition,
   and operator identity/authorization mechanism for terminal skip resolution.
3. Reference-data generator/source, calendar versioning, approval authority,
   content hashing, and statistical sufficiency beyond the seven-bucket code
   minimum.
4. Market calendar authority, timezone configuration, holidays, exceptional
   sessions, and schedule approval criteria/role.
5. Whether CPU-only injection remains a separate route; transaction ownership
   and applicable injection bounds.
6. Phase 11.18 anomaly-event grouping, response shape, API versioning, dashboard
   migration, and deprecation timing for `/api/anomaly-events`.
7. Expected telemetry/reference volumes and retention requirements; partitioning
   remains deferred until documented requirements justify it.
8. PostgreSQL driver, pool, connection configuration, transaction boundaries,
   and deployment/secret-management approach.
9. Role provisioning and separation of database owner, reference publisher,
   application, and offline evaluation users.
10. Whether the current worker activation gate (`simulation_speed == 60` and an
    available Phase 11.18 baseline) remains a deployment requirement. Until
    approved otherwise, preserve the source gate; do not infer that every
    runtime mode evaluates Phase 11.18.

Before implementation, validate DDL in a disposable PostgreSQL 18 environment;
exercise concurrent identical and conflicting sample inserts; race reference
child changes against approval; verify every approved slot has exactly seven
eligible, provenance-complete buckets; test DRAFT/APPROVED/RETIRED access;
verify attempt/decision status constraints, exactly three decisions and 21
provenance rows, retry history, crash recovery, and atomic checkpoint
advancement; test evaluation dataset composite FKs; verify stream/source-label
and injection/telemetry
composite FKs; race schedule approval/retirement against calendar binding and
interval mutation; verify the scorer's endpoint-inclusive sample query and
session/slot boundary behavior; and prove `ariviti_app` cannot access
evaluation data or mutate reference versions. No such SQL or runtime
validation was performed for this design document.

## 9. Explicit column nullability

This section is normative for the proposed initial schema. `NN` means
`NOT NULL`; `NULL` means nullable by design. Every column in the table
inventory is listed. Primary-key columns are NN. Foreign keys are NN except
where explicitly marked NULL. A nullable composite FK uses PostgreSQL's
default `MATCH SIMPLE`: if its optional component is NULL, the FK is skipped;
row checks and status checks below require every component to be NN whenever
the relationship is mandatory (especially for SCORED attempts/decisions).

### 9.1 Operational

| Table | Columns and nullability |
|---|---|
| `operational.telemetry_stream` | `stream_id text NN`; `stream_name text NN`; `source_label text NN`; `created_at timestamptz NN`; `enabled boolean NN`. |
| `operational.telemetry_sample` | `stream_id text NN`; `sampled_at timestamptz NN`; `source_label text NN`; `cpu_pct double precision NN`; `ram_pct double precision NN`; `tps bigint NN`; `workload_context jsonb NN`; `ingested_at timestamptz NN`. |
| `operational.market_schedule_version` | `schedule_version_id text NN`; `timezone_name text NN`; `source_description text NULL`; `lifecycle_state text NN`; `created_at timestamptz NN`; `approved_at timestamptz NULL` while DRAFT; `retired_at timestamptz NULL` until RETIRED. |
| `operational.market_calendar` | `local_date date NN`; `is_trading_day boolean NN`; `calendar_source text NN`; `schedule_version_id text NN`; `updated_at timestamptz NN`. |
| `operational.market_session` | `schedule_version_id text NN`; `local_date date NN`; `session_phase text NN`; `interval_no integer NN`; `opens_at timestamptz NN`; `closes_at timestamptz NN`. |
| `operational.detector_readiness` | `stream_id text NN`; `reference_version_id uuid NN`; `session_phase text NN`; `slot_start_local time without time zone NN`; `readiness_state text NN`; `eligible_bucket_count integer NN`; `checked_at timestamptz NN`; `explanation text NN`. Readiness is version/session/slot scoped; when no approved version exists, record the no-version outcome on an attempt rather than a readiness row without a version. |
| `operational.evaluation_attempt` | `attempt_id uuid NN`; `stream_id text NN`; `evaluation_at timestamptz NN`; `scorer_version text NN`; `attempt_number integer NN`; `reference_version_id uuid NULL` for non-scored outcomes before a reference is selected; `session_phase text NULL` and `slot_start_local time without time zone NULL` only when no valid session/slot can be assigned; `injection_id uuid NULL` when no injection is attributable; `status text NN`; `attempt_limit integer NN`; `worker_id text NN`; `claim_token uuid NN`; `lease_expires_at timestamptz NN`; `started_at timestamptz NN`; `completed_at timestamptz NULL` while STARTED; `outcome_reason text NULL` for STARTED/SCORED, NN for terminal SKIPPED/FAILED/INSUFFICIENT_DATA; `skip_resolution_kind text NULL` except NN for SKIPPED; `resolved_by text NULL`; `resolved_at timestamptz NULL`; `resolution_reason text NULL`. SCORED requires reference version, phase, slot, and completed time. OPERATOR_TERMINAL_SKIP requires all resolution audit fields; other outcomes must not fabricate them. |
| `operational.phase11_18_decision` | `attempt_id uuid NN`; `metric text NN`; `reference_version_id uuid NN`; `session_phase text NN`; `slot_start_local time without time zone NN`; `window_start timestamptz NN`; `window_end timestamptz NN`; `sample_count integer NN`; `status text NN`; `direction text NN`; `target_mean double precision NN`; `expected_mean double precision NN`; `robust_scale double precision NN`; `score double precision NN`; `threshold double precision NN`; `longest_abnormal_run_seconds integer NN`; `persistence_required_seconds integer NN`; `detection_latency_seconds double precision NULL` when no injection detection latency applies; `explanation text NN`; `decided_at timestamptz NN`. There is no decision-level stream or injection column; those are resolved through the attempt. |
| `operational.decision_reference_bucket` | `attempt_id uuid NN`; `metric text NN`; `reference_version_id uuid NN`; `session_phase text NN`; `slot_start_local time without time zone NN`; `ordinal smallint NN`; `bucket_start timestamptz NN`. Every composite-FK component is NN. |
| `operational.evaluator_checkpoint` | `stream_id text NN`; `scorer_version text NN`; `bootstrap_endpoint_at timestamptz NN`; `last_processed_endpoint_at timestamptz NULL` until the first terminal endpoint is committed; `updated_at timestamptz NN`. |
| `operational.anomaly_event` | `event_id uuid NN`; `stream_id text NN`; `metric text NN`; `status text NN`; `started_at timestamptz NN`; `last_detected_at timestamptz NN`; `closed_at timestamptz NULL` while open; `severity text NULL` where the API has no severity; `peak_score double precision NN`; `explanation text NN`; `created_at timestamptz NN`. |
| `operational.injection` | `injection_id uuid NN`; `stream_id text NN`; `injection_kind text NN`; `status text NN`; `requested_at timestamptz NN`; `scheduled_start_at timestamptz NULL` when unscheduled; `expires_at timestamptz NULL` when not applicable; `started_at timestamptz NULL` until started; `stopped_at timestamptz NULL` until stopped; `duration_seconds integer NN`; `actual_duration_seconds double precision NN`; `samples_injected bigint NN`; `metric_sample_counts jsonb NN`; `first_sample_at timestamptz NULL` before first sample; `last_sample_at timestamptz NULL` before first sample; `legacy_cpu_deviation_pct double precision NULL` for metric-target injections; `execution_error text NULL` absent an error. |
| `operational.injection_target` | `injection_id uuid NN`; `metric text NN`; `direction text NN`; `target_value double precision NN`. |
| `operational.injection_sample` | `injection_id uuid NN`; `stream_id text NN`; `sampled_at timestamptz NN`; `metric text NN`. All relationship columns are NN so every FK is enforced. |

### 9.2 Reference

| Table | Columns and nullability |
|---|---|
| `reference.dataset_version` | `reference_version_id uuid NN`; `version_name text NN`; `status text NN`; `source_kind text NN`; `generator_version text NULL` when source is not generated; `parameters jsonb NN`; `timezone_name text NN`; `calendar_version text NULL` when no authoritative calendar version is available; `created_at timestamptz NN`; `approved_at timestamptz NULL` while DRAFT; `retired_at timestamptz NULL` until RETIRED; `content_sha256 text NULL` while draft or when hashing is not part of the approved policy. Whether hash is required on approval is **PENDING APPROVAL**. |
| `reference.dataset_slot` | `reference_version_id uuid NN`; `session_phase text NN`; `slot_start_local time without time zone NN`. |
| `reference.telemetry_sample` | `reference_version_id uuid NN`; `sampled_at timestamptz NN`; `source_label text NN`; `cpu_pct double precision NN`; `ram_pct double precision NN`; `tps bigint NN`; `workload_context jsonb NN`. |
| `reference.bucket_15m` | `reference_version_id uuid NN`; `bucket_start timestamptz NN`; `bucket_end timestamptz NN`; `trading_date date NN`; `session_phase text NN`; `slot_start_local time without time zone NN`; `data_origin text NN`; `sample_count integer NN`; `unique_second_count integer NN`; `expected_sample_count integer NN`; `coverage_pct double precision NN`; `invalid_count integer NN`; `duplicate_second_count integer NN`; `structural_invalid_count integer NN`; `injected_sample_count integer NN`; `is_complete boolean NN`; `is_contaminated boolean NN`; `is_trading_day boolean NN`; `confirmed_anomalous boolean NN`; `aggregated_at timestamptz NN`; `source_provenance jsonb NN`. |
| `reference.bucket_sample` | `reference_version_id uuid NN`; `bucket_start timestamptz NN`; `sampled_at timestamptz NN`. All FK components are NN; UNIQUE `(reference_version_id, sampled_at)` enforces at most one bucket assignment for a sample in a version. |
| `reference.selected_bucket` | `reference_version_id uuid NN`; `session_phase text NN`; `slot_start_local time without time zone NN`; `ordinal smallint NN`; `bucket_start timestamptz NN`. All PK, unique, and FK target columns are NN. |

### 9.3 Evaluation

| Table | Columns and nullability |
|---|---|
| `evaluation.dataset` | `dataset_id uuid NN`; `name text NN`; `source_kind text NN`; `metadata jsonb NN`; `created_at timestamptz NN`; `content_sha256 text NULL` until a digest is available. |
| `evaluation.bucket` | `dataset_id uuid NN`; `bucket_start timestamptz NN`; `bucket_end timestamptz NN`; `trading_date date NN`; `session_phase text NN`; `slot_start_local time without time zone NN`. |
| `evaluation.incident` | `dataset_id uuid NN`; `incident_id uuid NN`; `metric text NN`; `scenario text NN`; `severity text NULL` when labels do not provide it; `direction text NULL` when direction is not defined; `started_at timestamptz NN`; `ended_at timestamptz NN`; `duration_seconds integer NN`; `magnitude double precision NULL` when unavailable; `metadata jsonb NN`. |
| `evaluation.label` | `dataset_id uuid NN`; `bucket_start timestamptz NN`; `metric text NN`; `is_anomaly boolean NN`; `incident_id uuid NULL` when no incident is associated; `label_source text NN`. The nullable incident component uses MATCH SIMPLE intentionally; when present, the composite FK requires that incident to belong to the same dataset. |
| `evaluation.split_assignment` | `dataset_id uuid NN`; `bucket_start timestamptz NN`; `split_name text NN`. |
| `evaluation.detector_run` | `run_id uuid NN`; `dataset_id uuid NN`; `detector_name text NN`; `scorer_version text NN`; `reference_version_id uuid NULL` when no reference dataset applies; `configuration jsonb NN`; `code_hash text NULL` if unavailable; `started_at timestamptz NN`; `completed_at timestamptz NULL` while running. |
| `evaluation.detector_result` | `run_id uuid NN`; `dataset_id uuid NN`; `bucket_start timestamptz NN`; `metric text NN`; `status text NN`; `score double precision NULL` when the run produces no score; `threshold double precision NULL` when not applicable; `latency_seconds double precision NULL` when unavailable; `reason text NULL` when no explanatory reason is emitted; `trace jsonb NULL` when detailed traces are not stored. Dataset/run/bucket FK columns are NN so both composite FKs are always checked. |

## 10. Composite-key and foreign-key target audit

The following exact target keys are required; do not reorder, omit, or change a
component in the corresponding FK:

| Referencing relationship | Exact referenced PK/UNIQUE key |
|---|---|
| `telemetry_sample(stream_id, source_label)` | `telemetry_stream UNIQUE (stream_id, source_label)` |
| `market_calendar(schedule_version_id)` | `market_schedule_version PK (schedule_version_id)` |
| `market_session(schedule_version_id)` | `market_schedule_version PK (schedule_version_id)` |
| `market_session(local_date, schedule_version_id)` | `market_calendar UNIQUE (local_date, schedule_version_id)`, deferred initially |
| `evaluation_attempt(injection_id, stream_id)` | `injection UNIQUE (injection_id, stream_id)`; NULL injection ID intentionally skips this optional FK under MATCH SIMPLE |
| `injection_target(injection_id)` | `injection PK (injection_id)` |
| `injection_sample(injection_id, stream_id)` | `injection UNIQUE (injection_id, stream_id)` |
| `injection_sample(injection_id, metric)` | `injection_target PK (injection_id, metric)` |
| `injection_sample(stream_id, sampled_at)` | `telemetry_sample PK (stream_id, sampled_at)` |
| `phase11_18_decision(attempt_id, reference_version_id, session_phase, slot_start_local, window_end)` | `evaluation_attempt UNIQUE (attempt_id, reference_version_id, session_phase, slot_start_local, evaluation_at)`; `window_end` is the same evaluation endpoint |
| `decision_reference_bucket(attempt_id, metric, reference_version_id, session_phase, slot_start_local)` | `phase11_18_decision UNIQUE (attempt_id, metric, reference_version_id, session_phase, slot_start_local)` |
| `decision_reference_bucket(reference_version_id, session_phase, slot_start_local, ordinal, bucket_start)` | `reference.selected_bucket UNIQUE (reference_version_id, session_phase, slot_start_local, ordinal, bucket_start)` |
| `selected_bucket(reference_version_id, session_phase, slot_start_local)` | `reference.dataset_slot PK (reference_version_id, session_phase, slot_start_local)` |
| `selected_bucket(reference_version_id, bucket_start, session_phase, slot_start_local)` | `reference.bucket_15m UNIQUE (reference_version_id, bucket_start, session_phase, slot_start_local)` |
| `bucket_sample(reference_version_id, bucket_start)` | `reference.bucket_15m PK (reference_version_id, bucket_start)` |
| `bucket_sample(reference_version_id, sampled_at)` | `reference.telemetry_sample PK (reference_version_id, sampled_at)` |
| `evaluation.label(dataset_id, bucket_start)` / `evaluation.split_assignment(dataset_id, bucket_start)` | `evaluation.bucket PK (dataset_id, bucket_start)` |
| `evaluation.label(dataset_id, incident_id)` | `evaluation.incident PK (dataset_id, incident_id)`; optional incident NULL intentionally skips this FK |
| `evaluation.detector_result(run_id, dataset_id)` | `evaluation.detector_run UNIQUE (run_id, dataset_id)` |
| `evaluation.detector_result(dataset_id, bucket_start)` | `evaluation.bucket PK (dataset_id, bucket_start)` |

Single-column FKs target the named parent PKs in the table inventory. The
decision-to-attempt FK includes `window_end` and the attempt's
`evaluation_at`; all five decision FK columns are NN. The attempt's reference
and session/slot components may be NULL only for non-scored outcomes, in which
case PostgreSQL MATCH SIMPLE prevents a decision row from matching that
attempt; a SCORED transition requires them to be NN. The SQL implementation
must separately enforce APPROVED lifecycle state because a normal FK proves
existence, not status.
