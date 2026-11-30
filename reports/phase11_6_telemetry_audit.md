# Phase 11.6 Telemetry Generator and Data Quality Audit

## Scope and verdict

This was a read-only audit. No source code, detector configuration, production
database, or historical data was changed. Disposable SQLite databases were used
for worker and API checks.

**Verdict: NOT READY FOR RELIABILITY CLAIMS; DEMONSTRABLE PIPELINE FUNCTIONALITY
IS READY WITH LIMITATIONS.**

The generator is continuous and structurally consistent, and the worker and API
persist and serve data correctly. However, the complete-day worker run produced
substantial normal-operation detector flags. Generator realism and detector
compatibility therefore require remediation or explicit demo qualification
before reliability claims are made.

## Architecture inspected

- [telemetry/generator.py](../telemetry/generator.py): one-second synthetic
  samples, UTC persistence timestamps, IST session classification.
- [telemetry/worker.py](../telemetry/worker.py): generator consumption,
  detector evaluation, persistence, retry and scheduling.
- [telemetry/storage.py](../telemetry/storage.py): SQLite schema, constraints,
  timestamp idempotency and detector state.
- [telemetry/detector.py](../telemetry/detector.py): adaptive CPU detector and
  reference baselines.
- [telemetry/api.py](../telemetry/api.py): health, telemetry and anomaly-event
  reads.
- Dashboard routes and existing API/injection tests were inspected.

## Generator measurements

Three deterministic calendar days were generated in memory with seed `116001`
(259,200 one-second rows, including off-session time).

| Phase | Rows | CPU mean/stdev | RAM mean/stdev | TPS mean/stdev |
|---|---:|---:|---:|---:|
| opening | 8,100 | 62.495 / 7.194 | 62.024 / 4.519 | 4,110.225 / 911.765 |
| midday | 48,600 | 50.298 / 4.893 | 60.016 / 4.495 | 2,830.202 / 512.378 |
| closing | 10,800 | 68.028 / 9.254 | 63.013 / 4.471 | 4,902.428 / 1,152.930 |
| weekday off-session | 191,700 | 24.214 / 7.943 | 46.011 / 5.007 | 325.287 / 674.439 |

All generated values were within the declared metric bounds. Each metric had
thousands of distinct values per active phase, so the output was not a fixed
repetition. CPU/TPS correlation during open samples was `0.8282`; CPU/RAM was
`0.1931`; RAM/TPS was `0.1910`. The weak RAM correlations are consistent with
RAM being independently sampled and should be treated as a realism limitation,
not as evidence of a defect by itself.

## Timestamp and boundary quality

- Timestamps were strictly ordered.
- Cadence was exactly one second: min, max and mean interval were `1.0s`;
  interval standard deviation was `0.0`.
- No duplicates, missing seconds or out-of-order samples were observed in the
  generated sequence.
- IST boundaries classified as expected:
  - 09:15:00 opening
  - 10:00:00 midday
  - 14:30:00 closing
  - 15:30:00 off-session
- UTC persistence was correct in the worker check: 09:15 IST was stored as
  `03:45:00+00:00`.

Large one-second jumps were observed (`CPU 30.48`, `RAM 33.73`, `TPS 3,620`).
These occur around session/ramp transitions and burst/noise behavior. The audit
does not establish that every such jump is realistic for a real exchange.

## Worker, persistence and restart

A complete 09:15–15:30 simulated day (22,500 rows), seed `116002`, was processed
through `worker.process_sample()` into a disposable database:

- Persisted rows: `22,500 / 22,500`
- First timestamp: `2026-10-27T03:45:00+00:00`
- Last timestamp: `2026-10-27T09:59:59+00:00`
- Persistence elapsed time: `112.06s`
- Rows were unique and ordered.
- The run recorded `728` anomaly events and `9,175` flagged samples.

Restart was tested with five samples before and five after reconstructing the
detector from persisted runtime state. It produced `10 / 10` rows, with no
duplicates and continuous ordered timestamps. The initial failed harness
attempt passed the six-value runtime-state tuple as positional constructor
arguments; this was a test-harness error, not a production defect. The
corrected check passed.

## Detector compatibility finding

Reference baseline construction produced 500 `weekday_market_session`, 512
`weekday_off_session`, and 512 `weekend` observations. Thus baseline data is
available for each context. Nevertheless, the complete-day normal run produced
many flags and persisted events despite no injected anomaly:

- `9,175` flagged samples in `22,500` normal generated samples.
- `728` persisted anomaly events.

This is a material normal-operation false-alert observation. It may reflect the
interaction between the generator's second-level noise/ramp/burst behavior and
the adaptive detector's CPU residual rules. The audit did not change thresholds
or attempt tuning, so it does not identify a safe corrective parameter.

The measurement is not a formal false-positive rate for production: the run was
one deterministic synthetic day and event/sample units are different. It is
nevertheless sufficient to say that the generator is not yet demonstrated to be
compatible with reliable normal-operation detection.

## API and dashboard smoke checks

Against a disposable initialized database:

- `/api/health`: HTTP 200
- `/api/telemetry`: HTTP 200, returned persisted rows
- `/api/anomaly-events`: HTTP 200

The existing focused pipeline tests passed: **70 passed, 1 warning**. The warning
is the existing Starlette/httpx `TestClient` deprecation warning. The dashboard
route and JavaScript checks were previously verified in the Phase 11.5G
demo-readiness audit; they were not altered here.

## Data-quality limitations

This audit did not claim:

- real-market realism,
- multi-process restart recovery,
- network/API load capacity,
- a production false-positive rate,
- 98% recall,
- independent holdout reliability.

The custom multi-session legacy sampler and the relationship between RAM and
workload need additional assessment. The one-day normal detector result is the
most important blocker for detector-compatibility claims.

## Changes and database safety

No source/configuration files were modified. No production or historical
database was opened for writing. Temporary disposable databases were used and
removed after checks (Windows SQLite cleanup may require a short lock-release
delay).
