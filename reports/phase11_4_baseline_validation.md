# Phase 11.4 baseline validation

The final target trading date (`2026-10-26`) has 25 exact local slots and three
independent metric decisions per slot: 75 rows in
`phase11_4_baseline_readiness.json`. Every row is `BASELINE_READY` with
`selected_bucket_count >= 7`. Opening, active-trading, and closing slots are
present.

Historical buckets use the accelerated simulation origin and are not injected.
The detector selected same-session, exact-slot prior buckets, excluding
incomplete, contaminated, injected, and confirmed-anomalous observations.
`PRAGMA integrity_check` returned `ok`.

The first seven observations naturally show `INSUFFICIENT_DATA` or
`WARMING_UP`; readiness is evaluated at the target date after the required
history has accumulated. No readiness or scoring rule was bypassed.
