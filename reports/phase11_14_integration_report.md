# Phase 11.14 — Phase 11.10 Live Demo Integration

## Result

Implemented an opt-in, demo-only Phase 11.10 shadow detector alongside the
existing official detector. The selected candidate remains explicitly
`EXPERIMENTAL — NOT APPROVED FOR PRODUCTION`; its frozen configuration was not
changed and still says `eligible_for_integration: false`.

The final code and focused validation pass. A disposable browser demo showed
the official and experimental CPU, RAM, and TPS decisions together. The
existing live database was not changed and is **not ready for live experimental
scoring**: it contains 478 irregularly spaced samples and does not yet have a
15-minute bucket table or seven complete same-slot reference buckets. The live
dashboard must show `INSUFFICIENT_DATA` / `WARMING_UP` until that real history
exists.

## What changed

- Added [experimental_shadow.py](../telemetry/experimental_shadow.py): uses the
  frozen Phase 11.10 scorer/configuration; reads primary telemetry through a
  read-only connection; requires 900 consecutive one-second samples and seven
  complete, clean, comparable historical buckets; excludes contaminated,
  injected, invalid, duplicate, and officially anomalous history; and stores
  results in a separate SQLite sidecar.
- Updated [worker.py](../telemetry/worker.py): dispatches completed-bucket
  shadow work to an independent daemon thread. It never waits for scoring
  before continuing telemetry writes. The path is disabled unless
  `PHASE11_14_ENABLE_SHADOW_DEMO=1`.
- Updated [api.py](../telemetry/api.py): added read-only
  `GET /api/experimental/15m`. Dashboard/API refresh only reads persisted
  results; it never runs the experimental detector. The health mode gains a
  fixture-only value when explicit fixture mode is enabled.
- Updated [index.html](../dashboard/index.html),
  [dashboard.js](../dashboard/dashboard.js), and
  [styles.css](../dashboard/styles.css): a separate experimental section shows
  official and Phase 11.10 status, agreement, metric/direction, score,
  readiness, timestamp, and delay availability. The warning remains visible.
- Added [phase11_14_fixture.py](../telemetry/phase11_14_fixture.py): creates a
  new, separately marked fixture only; refuses existing databases/sidecars;
  runs the existing official pipeline and the shadow scorer over seven clean
  reference buckets plus controlled CPU, RAM, and TPS targets. The worker
  intentionally refuses this historical-synthetic fixture.
- Added [test_experimental_shadow.py](../tests/test_experimental_shadow.py):
  covers three metric injections, true official-vs-experimental decisions,
  duplicate suppression, API/dashboard output, sidecar isolation, and worker
  continuity.

The official per-second detector, official bucket scoring logic, Phase 11.10
scorer, and selected thresholds were not edited. The new API contract is
additive; regular `/api/health` mode behavior is unchanged unless the explicit
disposable-fixture flag is set.

## Safety and database protection

- Pre-change copies and hashes are at
  [data/backups/phase11_14_prechange_20261106_114954](../data/backups/phase11_14_prechange_20261106_114954).
  The backup covers 13 source/config/database files, including both demo
  databases.
- The current `data/telemetry.db`, `data/simulation_60x.db`, frozen selected
  configuration, official detector, and Phase 11.10 scorer have SHA-256 hashes
  matching their pre-change backups.
- `data/telemetry.db` passed SQLite `quick_check`; it still has 478 samples.
  `telemetry_buckets_15m` is absent, so no complete live bucket count or
  seven-bucket readiness can be asserted.
- No worker or API process was left running. No live experimental sidecar was
  created, and no live telemetry, anomaly, official decision, or detector-state
  rows were written during validation.
- The disposable browser fixture and its sidecar each passed `quick_check`.
  The fixture had 9,000 samples, 678 official pipeline decisions, and 30
  separate shadow decisions. A browser refresh left those shadow decisions
  unduplicated.
- No Git status is available: the workspace is not a Git repository.

## Validation and findings

The focused command
`python -m pytest tests/test_experimental_shadow.py tests/test_15m_api.py tests/test_demo_injection.py tests/test_multi_metric_detection.py tests/test_experimental_15m.py -q`
passed **45 tests**. This includes:

- CPU, RAM, and TPS injected target tests: all three were scored independently
  by the frozen experimental scorer and the existing official pipeline; each
  showed seven clean reference buckets and an actual high-anomaly result.
- Duplicate processing: the second sidecar processing pass wrote zero rows.
- Database separation: primary telemetry and official decision counts were
  unchanged by shadow processing; the official event table remained unchanged.
- Worker continuity: the real worker ran on a disposable database for at least
  three one-second samples with shadow enabled; the sample intervals were
  within the test's 0.8–1.2 second bound, and SQLite integrity passed.
- Independent scheduling: a blocked shadow thread did not prevent a primary
  telemetry insert.
- API and dashboard: the route returned stored results; static dashboard
  content includes the separated section.
- Existing injection, multi-metric, 15-minute API, and frozen experimental
  scorer regressions passed.

An interactive browser check ran the dashboard against a fresh disposable
fixture on port 8765. It displayed the `DISPOSABLE TEST FIXTURE — NOT LIVE
TELEMETRY` mode, 10 experimental cards, 100 official analysis cards, and no
analysis or experimental errors. A manual refresh completed and kept the
sidecar at 30 decisions. On the fixture's injected targets, the official and
experimental outputs were:

| Target metric | Official | Phase 11.10 | Agreement |
|---|---|---|---|
| CPU | HIGH_ANOMALY | HIGH_ANOMALY | AGREE |
| RAM | HIGH_ANOMALY | HIGH_ANOMALY | AGREE |
| TPS | HIGH_ANOMALY | HIGH_ANOMALY | AGREE |

These are controlled fixture results, not live telemetry or evidence of
production eligibility. Detection delay is shown as not measurable because
the samples have no incident-onset timestamp.

The unfiltered `python -m pytest -q` attempt could not collect because pytest
also discovers same-named test modules inside the preserved backup tree. The
retry `python -m pytest -q --ignore=data/backups` reached 92% with no failures
reported in the output, but was stopped before completion; it is not counted as
a passing full-suite run. The focused run above is the final completed test
result. Pytest also emitted the repository's existing
`pytest-asyncio` loop-scope deprecation warning.

## Endpoints and startup

- New: `GET /api/experimental/15m?limit=20`
- Existing: `/api/telemetry/15m`, `/api/health`, and dashboard routes remain
  available.
- Live URL: `http://127.0.0.1:8000/dashboard/`
- Clearly marked disposable fixture URL: `http://127.0.0.1:8001/dashboard/`

Exact PowerShell commands and the fixture workflow are in
[phase11_14_demo_startup_guide.md](./phase11_14_demo_startup_guide.md).

## Known limitations

- Do not treat this candidate as production-approved. The selected config
  remains ineligible and the previously documented replay disagreements are
  unresolved.
- Live readiness remains insufficient until real, complete, clean historical
  same-session/same-slot data exists. The current live database cannot validate
  CPU/RAM/TPS live detections.
- A 5:30 PM IST run is outside the configured market sessions; it cannot
  complete a new in-session 15-minute target bucket.
- The fixture is for side-by-side UI demonstration only. It must not be used
  for approval, copied over the live database, or started with the telemetry
  worker.
- Detection delay is not available without an incident onset timestamp.
