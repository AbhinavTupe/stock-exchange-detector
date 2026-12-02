# PostgreSQL Stage 1: one-way copy and verification

Stage 1 adds an explicit, one-way tool for copying an existing SQLite database
into an isolated PostgreSQL schema. The application remains SQLite-backed; this
does not change API, worker, detector, dashboard, or defaults.

## Stage 2: API read backend

The API can optionally read the dashboard's health, recent telemetry, and
anomaly-event endpoints from a Stage 1 copied schema. SQLite remains the
default. Set `TELEMETRY_READ_BACKEND=postgres` and `TELEMETRY_POSTGRES_DSN`;
`TELEMETRY_POSTGRES_SCHEMA` selects the copied schema and defaults to
`stage1_sqlite_copy`. PostgreSQL API transactions are read-only. An unavailable
or invalid PostgreSQL target returns an API error; the API does not fall back to
SQLite for these endpoints.

The 15-minute, early-warning, history, experimental, graph, and injection
endpoints remain SQLite-backed. This includes all worker/detector reads and
writes, plus the `*.experimental-shadow` and `*.phase11_18-live` sidecars.
Early-warning requests continue to persist completed short-window decisions in
SQLite. PostgreSQL support does not change dashboard behavior or SQLite
defaults.

The existing [`001_initial_schema.sql`](../sql/migrations/001_initial_schema.sql)
is a proposed normalized PostgreSQL design. Its 27 tables and 18 named indexes
do not match the live SQLite database's table names or columns, and its
`timestamptz` columns would normalize source timestamp text. It is therefore not
applied by this Stage 1 utility. Instead, the utility creates a separate schema
with source table names, translated column types, constraints, and explicit
indexes; UTC timestamps stored as SQLite text remain PostgreSQL `text`.

## Usage

Set `TELEMETRY_POSTGRES_DSN` in the process environment using the local
credential mechanism approved for the target, then run:

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_copy `
  --source data\presentation_live_YYYYMMDD_HHMMSS_NNN.sqlite3 `
  --schema stage1_sqlite_copy

.\.venv\Scripts\python.exe -m telemetry.postgres_verify `
  --source data\presentation_live_YYYYMMDD_HHMMSS_NNN.sqlite3 `
  --schema stage1_sqlite_copy
```

The tools never print the DSN. The copy opens SQLite read-only. If a SQLite
rollback-journal, WAL, or shared-memory sidecar exists, it copies the database
and sidecars to a temporary directory and performs any recovery there; the
original database and sidecars are never modified. Copying is batched and
transactional.

Before allowing writes to a copied database, reset its identity/sequence
counters (Stage 3). Run verification only against a stopped source database or
a copy of it.

An existing non-empty destination schema is refused. `--replace` on the copy
command drops and recreates only the selected schema and is destructive; use a
dedicated throwaway schema. Verification checks table/column/type inventories,
row counts, order-independent full-row and per-column checksums, timestamp
minima/maxima, explicit index names, and the total expected PostgreSQL index
count. It exits nonzero on any difference.

The selected live database currently has 17 application tables and four
explicit SQLite indexes. SQLite `INTEGER PRIMARY KEY` rowid tables do not have
separate SQLite indexes, while PostgreSQL creates a primary-key index for each;
the verifier accounts for those expected PostgreSQL indexes.

The current 001 migration has 27 tables, 18 explicitly declared indexes (two
are unique indexes), 27 primary keys, and 14 unique constraints: 59 expected
PostgreSQL index structures in total if that proposed schema is applied. That
count belongs to the normalized design, not the live SQLite database. Stage 1
reports and checks the index count for the selected SQLite-derived schema
separately.
