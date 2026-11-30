# Phase 11.4 final validation closure

## TPS validation

The existing isolated worker was advanced to the next valid session without
replaying or rebuilding history. Dashboard-triggered 900-second injections
produced:

| Metric | Injection | Bucket | Samples | Baseline | Score / threshold | Decision |
|---|---|---|---:|---:|---:|---|
| TPS HIGH | `99398a6f-40e0-4de6-89b0-273601443d28` | `2026-10-27T04:15:00Z` | 900 | 3655.5, MAD 16.5, scale 150 | 42.2967 / 5 | HIGH_ANOMALY |
| TPS LOW | `82b41a7e-4fec-4b12-98b4-eea1f94114f8` | `2026-10-27T04:45:00Z` | 900 | 3151.5, MAD 11.0, scale 150 | 21.01 / 5 | LOW_ANOMALY |

Both buckets were complete, baseline-ready, and selected seven observations.
The persisted API response and dashboard status agreed.

## Simultaneous validation

Injection `c8b3253d-9c89-464e-bd27-90a304bf5db2` persisted 900 samples for
each CPU, RAM, and TPS target. Bucket `2026-10-27T05:15:00Z` produced
independent `HIGH_ANOMALY` decisions:

* CPU: score 48.485, threshold 6.0, baseline median 51.515, MAD 0.065.
* RAM: score 40.1, threshold 6.0, baseline median 59.9, MAD 0.09.
* TPS: score 46.9267, threshold 5.0, baseline median 2961.0, MAD 10.0.

The dashboard showed the completed simultaneous injection and the API returned
the matching 15-minute record. Screenshot:
`phase11_4_dashboard_simultaneous.png`.

## Analytics audit

The API returned `status=partial` for all requested windows:

* 7-day: 6,117 of 10,080 expected samples, 60.685% coverage.
* 15-day: 17,637 of 21,600 expected samples, 81.653% coverage.
* 30-day: 39,237 of 43,200 expected samples, 90.826% coverage.

The API identifies its source as the `reference_v2 synthetic historical
dataset`; it does not fabricate missing days. The dashboard consumes these
same API responses. The demo database independently contains 11 complete
trading dates, so it is complete for 7 days but partial for 15 and 30 days.

## Pipeline and isolation

Historical samples -> baseline preparation -> accelerated worker -> completed
15-minute bucket -> independent detector decisions -> SQLite -> FastAPI ->
dashboard were all observed in the evidence. SQLite integrity was `ok`, there
were no pending injections, temporary API/worker processes were stopped, and
the production SHA-256 remained
`FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`.

Frozen thresholds, floors, formulas, aggregation, session boundaries, and
eligibility rules were not modified.
