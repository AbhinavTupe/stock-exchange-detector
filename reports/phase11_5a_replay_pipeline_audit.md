# Phase 11.5A replay pipeline audit

## Previous violation

The previous `telemetry/demo_replay.py` implementation directly inserted
generated rows into `telemetry_samples` with SQLite batch writes. That bypassed
the production-equivalent worker path.

## Corrected processing path

Every generated sample now follows:

`generate_sample` -> context enrichment -> `worker.process_sample` ->
detector evaluation/state update -> `storage.save_sample_and_detection` ->
`process_completed_bucket_windows` -> normal bucket aggregation, baseline
calculation, metric scoring, and decision persistence.

The replay preserves supplied historical timestamps and sample ordering.
`process_sample` does not use wall-clock time for sample persistence. The
replay contains no direct insertion of completed buckets, baselines, or metric
decisions.

## Validation evidence

Validation database:
`C:\Users\abhin\AppData\Local\Temp\phase11_5a_final_validation.db`

The same disposable database was used for both operations:

| Operation | Expected calls | Processed | Samples added | Duplicate timestamps |
|---|---:|---:|---:|---:|
| `seed_overlap` | 2 | 2 | 2 | 0 |
| `full_day` | 86,400 | 86,400 | 86,398 | 2 skipped overlaps |
| **Net** | **86,402 calls** | **86,402** | **86,400** | **2** |

The second operation intentionally reused the first operation's two timestamps;
therefore no samples were lost or unaccounted for.

The normal finalizer returned 37. The retained row-level comparison identifies
all 37 new buckets:

* 12 buckets for trading date `2026-10-27`, all
  `accelerated_simulation`, complete, uncontaminated, and 900 samples each.
* 25 buckets for trading date `2026-10-28`, all
  `accelerated_simulation`, complete, uncontaminated, and 900 samples each.

For `2026-10-28`, all 25 expected exact slots have a completed bucket and three
metric decisions, for 75 decisions total. Every decision is
`BASELINE_READY` with at least seven selected observations.

## Integrity and frozen configuration

The disposable database passed SQLite `integrity_check` with `ok`.
Configuration snapshots before and after replay are value-for-value identical,
including `score_scale_multiplier=1.4826`, `minimum_samples=100`,
`window_size=512`, and the existing MAD/quarantine/residual settings.

The original Phase 11.4 demo hash remains:
`1823AD36884CE8D3703AB3F6695D61EC34672FA9F3BD8789495F5017F336A158`.
The production hash remains:
`FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`.

## Tests

Focused validation:
`python -m pytest -q tests\test_demo_replay.py tests\test_demo_injection.py tests\test_multi_metric_detection.py tests\test_bucket_analysis.py tests\test_bucket_scoring.py tests\test_15m_api.py tests\test_phase11_2_validation.py`
-> **63 passed**.

Full validation:
`python -m pytest -q --ignore=data/backups`
-> **263 passed**, no failures or skips. The only output warning is the
existing pytest-asyncio fixture-loop-scope deprecation warning.

Changed files: `telemetry/demo_replay.py`, `tests/test_demo_replay.py`, and the
Phase 11.5A reports. Frozen detector behavior and API contracts were not
changed.
