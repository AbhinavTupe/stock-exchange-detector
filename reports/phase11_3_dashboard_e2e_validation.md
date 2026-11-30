# Phase 11.3 Dashboard E2E Validation

## Execution

The actual dashboard was opened against disposable accelerated databases. The
Start control was used for all six directions: CPU HIGH, CPU LOW, RAM HIGH,
RAM LOW, TPS HIGH and TPS LOW. Each request was accepted by the API, activated
by the worker, and completed with 900 tagged samples. The dashboard displayed
the selected metric, direction, target, duration, sample count and completed
state.

The first run was off-session. Its persisted decisions were
`INSUFFICIENT_DATA` because the evaluator selected one comparable bucket. A
fresh opening-session run repeated CPU HIGH through the UI and completed the
worker path; its 04:00 UTC bucket had median 73.305, baseline median 65.2,
MAD 0, scale 1, threshold 6, and selected bucket count 1. The persisted and
API result was `INSUFFICIENT_DATA`.

## Interpretation

The injection path is proven, but the detector acceptance criterion is not:
the runs did not have seven eligible same-session, exact-slot historical
buckets at evaluation time. Since readiness was not achieved, no HIGH/LOW
score or official anomaly decision can be claimed for these UI-triggered
cases.

The earlier Phase 11.3 matrix remains valid for worker/API-controlled
full-bucket detection and is not overwritten. Its CPU/RAM/TPS HIGH/LOW results
must not be relabeled as dashboard-initiated.

## Start/Stop

The prior isolated dashboard run verified Start -> active -> Stop, persisted
tagged samples, displayed `DEMO INJECTED`, and stopped further injection.
Invalid target handling returned HTTP 422 without clamping.

## Isolation

The runs used temporary databases and ports 8770/8771. Production and
historical database content was not modified. Workers and API servers were
stopped and temporary databases removed.
