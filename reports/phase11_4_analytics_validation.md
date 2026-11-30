# Phase 11.4 analytics validation

This is a read-only comparison against the existing `reference_v2/samples.csv`
and the API implementation. The fixed audit clock was
`2026-11-04T12:32:36Z`; each requested interval was `[as_of - days, as_of)`.

| Window | Independent samples / expected | Independent points | API status / points | Values match | Gaps / duplicates |
|---|---:|---:|---|---|---|
| 7 days | 6,117 / 10,080 | 5 | `partial` / 5 | VERIFIED | 0 / 0 |
| 15 days | 17,637 / 21,600 | 13 | `partial` / 13 | VERIFIED | 0 / 0 |
| 30 days | 39,237 / 43,200 | 28 | `partial` / 28 | VERIFIED | 0 / 0 |

The independent calculation parsed the same CSV rows, applied the API’s
inclusive-start/exclusive-end UTC boundary, grouped by Asia/Kolkata calendar
date, and calculated arithmetic means for CPU, RAM, and TPS. Every returned
daily point, sample count, and metric value matched the API response exactly.
The API correctly reports partial coverage rather than claiming complete
windows.

The API implementation does not aggregate completed demo 15-minute SQLite
buckets for these endpoints. It reads the configured reference CSV, rejects
duplicate timestamps and invalid values, and reports coverage based on its
one-minute expected sample count. Therefore this audit cannot legitimately
claim that the analytics endpoints are a database-bucket view. The demo
database independently contains 11 complete trading dates; that is sufficient
for 7 calendar days but not 15 or 30.

Dashboard/API agreement is only **PROVISIONALLY VERIFIED**: the saved browser
evidence shows the simultaneous injection completed and the earlier browser
text contained the metric anomaly labels, but the server is now stopped and a
fresh DOM/API capture cannot be recovered without starting a service. No
dashboard claim is used to strengthen the database/API comparison.
