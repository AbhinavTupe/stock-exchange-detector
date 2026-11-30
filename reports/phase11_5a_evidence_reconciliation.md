# Phase 11.5A evidence reconciliation

## Final status: ACCEPTED

This reconciliation uses the retained disposable database
`C:\Users\abhin\AppData\Local\Temp\phase11_5a_final_validation.db`. The
original Phase 11.4 database and production database were not replay targets.

## Replay and sample accounting

[`telemetry/demo_replay.py`](../telemetry/demo_replay.py) calls
`process_sample` once for every generated sample. The focused test in
[`tests/test_demo_replay.py`](../tests/test_demo_replay.py) executes the path
and verifies two calls produce two persisted rows. The runtime summary path is
also executed by a regression test.

Both replay operations used the same disposable database. The first added two
samples at the start of `2026-10-28`; the second made 86,400 calls over that
same start timestamp. Its first two timestamps were expected conflicts and
were skipped, so it added 86,398 rows. The exact net addition is therefore
86,400 samples, with no unexplained discrepancy and zero duplicate timestamps
after replay.

## Finalizer and 37-bucket breakdown

The finalizer returned 37 and the row-level before/after comparison accounts
for every new row:

| Trading date | Data origin | Complete | Contaminated | Samples per bucket | New buckets |
|---|---|---:|---:|---:|---:|
| 2026-10-27 | accelerated_simulation | 12 | 0 | 900 | 12 |
| 2026-10-28 | accelerated_simulation | 25 | 0 | 900 | 25 |
| **Total** | | | | | **37** |

The extra 12 rows are prior-date buckets made eligible by the expanded
historical timestamp range; they are not unexplained replay duplicates.

## Exact-slot verification

For replay date `2026-10-28`, all 25 expected slots have one completed bucket.
Each slot has CPU, RAM, and TPS decisions: 75 metric decisions total. Every
decision reports `BASELINE_READY` and at least seven selected observations.
No slot is missing a metric decision.

## Configuration and isolation

The before and after configuration snapshots match value-for-value for every
context. Detector thresholds, scale floors, median/MAD scoring, aggregation,
readiness, and eligibility logic were not modified.

SQLite integrity is `ok`. The original demo hash is unchanged at
`1823AD36884CE8D3703AB3F6695D61EC34672FA9F3BD8789495F5017F336A158`; the
production hash is unchanged at
`FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`.
No demo Python process remains.

## Regression

Focused tests: **63 passed**.
Full suite (`python -m pytest -q --ignore=data/backups`): **263 passed**, no
failures or skips. The existing pytest-asyncio deprecation warning remains.
