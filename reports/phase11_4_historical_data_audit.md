# Phase 11.4 historical data audit

## Result

The disposable database is `C:\Users\abhin\AppData\Local\Temp\ariviti_phase11_4_demo.db`.
It contains 1,273,327 telemetry samples and 250 finalized 15-minute buckets. SQLite
integrity returned `ok`.

The replay generated 14 calendar days and used the existing generator and
`process_completed_bucket_windows` aggregation, baseline, and decision path. The
calendar contains all 25 exchange slots for the target trading date
`2026-10-26`; the final target date has seven eligible prior observations per
slot and metric. Generated samples are marked `data_origin=accelerated_simulation`,
`simulation_only=true`, and `demo_history=true`.

The replay utility batches sample rows directly into the disposable telemetry
table for performance, then uses the production bucket finalizer for all buckets,
baselines, and decisions. It does not insert completed buckets, baselines, or
decisions directly. This is a demo-only persistence shortcut and is a limitation
against a literal sample-by-sample worker replay; the detector path itself is the
normal implementation.

## Initial blocker and resolution

The earlier seven-calendar-day history did not provide seven same-session,
exact-slot eligible observations. Calendar coverage alone is not baseline
coverage. The 14-day exact-slot replay resolved readiness for the final target
date.

The two missing TPS decisions in the first dashboard run are not a detector
failure: the injections started at 10:03:57 UTC and 10:37:13 UTC, while the
frozen closing session ends at 10:00 UTC. No official bucket is defined for
those samples.

## Isolation

The production database was fingerprinted before the demo and was not opened for
write. The demo API used port 8772 and the demo worker used only the temporary
database. Final process shutdown and production hash comparison are recorded in
the final acceptance report.
