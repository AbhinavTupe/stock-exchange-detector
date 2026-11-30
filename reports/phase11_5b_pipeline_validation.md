# Phase 11.5B End-to-End Anomaly Detection Pipeline Validation

## Verdict: ACCEPTED

This validation preserved Phase 11.5A and used disposable copies only:

* `C:\Users\abhin\AppData\Local\Temp\phase11_5b_pipeline_validation.db`
* `C:\Users\abhin\AppData\Local\Temp\phase11_5b_simultaneous.db`

The detailed machine-readable evidence is in
[phase11_5b_validation.json](./phase11_5b_validation.json).

## Execution flow

The observed production-equivalent flow is:

`generate_sample` -> optional metric injection in the worker loop ->
`worker.process_sample` -> detector evaluation and state update ->
`save_sample_and_detection` -> completed 15-minute bucket finalizer ->
same-session/exact-slot baseline selection -> independent CPU/RAM/TPS
median/MAD scoring -> persisted metric decisions -> FastAPI
`/api/telemetry/15m` -> dashboard metric cards.

The generator supplies market-session workload variation. `process_sample`
accepts the historical timestamp, persists telemetry, and marks injected
samples. The finalizer requires complete buckets and applies the existing
eligibility and contamination rules. The API joins bucket, baseline, CPU
compatibility, and metric decision records. The dashboard renders the
independent metric decisions, readiness, scores, thresholds, duration, and
coverage.

The legacy CPU compatibility API remains additive to the metric decision API.
No detector, threshold, baseline, aggregation, or readiness code was changed.

## Normal control

One normal opening-session bucket was processed through `process_sample` for
all 900 seconds and finalized through the normal finalizer. CPU, RAM, and TPS
were all `NORMAL` with `BASELINE_READY` and seven selected observations.
There were no false positives in the five normal metric controls across the
six independent scenario rows.

## Independent anomaly scenarios

Each scenario used a 900-second scheduled injection and 900 persisted samples.
The six cases were CPU HIGH/LOW, RAM HIGH/LOW, and TPS HIGH/LOW. Every target
bucket was complete, had 900 samples, was marked contaminated because it was
injected, and had a ready seven-bucket baseline. The persisted status matched
the requested direction for all six cases:

| Metric | HIGH | LOW | TP | FN |
|---|---:|---:|---:|---:|
| CPU | 1/1 | 1/1 | 2 | 0 |
| RAM | 1/1 | 1/1 | 2 | 0 |
| TPS | 1/1 | 1/1 | 2 | 0 |

The persisted baseline medians, MADs, robust scales, directional scores, and
thresholds are retained in the JSON evidence. Independent recalculation uses
the frozen formula and agrees with every persisted score.

## Simultaneous anomaly

On a clean disposable copy, one 900-second injection set CPU HIGH to 100%,
RAM LOW to 0%, and TPS HIGH to 10,000. The completed bucket had 900/900
samples. Three independent decisions were persisted:

* CPU: `HIGH_ANOMALY`, `BASELINE_READY`
* RAM: `LOW_ANOMALY`, `BASELINE_READY`
* TPS: `HIGH_ANOMALY`, `BASELINE_READY`

Each metric had its own median, MAD, scale, directional scores, and threshold.
All scores independently recalculated exactly. Database and API fields had
zero mismatches. The dashboard displayed the same three statuses, readiness,
scores, thresholds, 100% coverage, and 15-minute duration.

## Performance

The confusion-matrix unit is a completed metric decision. Across six genuine
independent anomalies and five normal-control rows per metric:

| Metric | TP | FN | FP | TN | Recall | Precision | FPR |
|---|---:|---:|---:|---:|---:|---:|---:|
| CPU | 2 | 0 | 0 | 5 | 100% | 100% | 0% |
| RAM | 2 | 0 | 0 | 5 | 100% | 100% | 0% |
| TPS | 2 | 0 | 0 | 5 | 100% | 100% | 0% |

By session, the tested cases were:

| Session | TP | FN | FP | TN |
|---|---:|---:|---:|---:|
| Opening | 1 | 0 | 0 | 5 |
| Active trading | 4 | 0 | 0 | 8 |
| Closing | 1 | 0 | 0 | 2 |

Detection delay was one completed 15-minute bucket, or 900 seconds, for
these sustained scenarios. These figures are not production accuracy claims:
the sample is synthetic, small, extreme, and not prevalence-representative.
No mild, short-lived, or below-threshold cases were included in the confusion
matrix.

## Missed-anomaly and pipeline-gap investigation

No false negative occurred among the six valid sustained cases. An additional
attempt was intentionally not counted: the finalizer had been run before its
samples were inserted, producing an empty incomplete bucket and
`INSUFFICIENT_DATA` decisions. The samples were persisted afterward, but the
existing bucket row was not retroactively rebuilt.

The smallest corrective action would be operational sequencing: finalize only
after the complete sample interval, or explicitly reprocess a bucket after
late samples. This was not implemented because it would alter frozen
pipeline behavior and was outside this validation-only task.

## Reconciliation

For every counted scenario:

1. Generated samples: 900.
2. Persisted samples: 900.
3. Completed bucket: 900 samples, complete, 100% coverage.
4. Baseline: seven selected same-slot observations.
5. Independent score recalculation: matched persisted score.
6. Persisted decision: matched expected direction.
7. API response: zero relevant field mismatches.
8. Dashboard: displayed matching statuses and supporting values.

## Safety and regression

* Focused tests: **60 passed** in 31.50 seconds.
* Full suite: **263 passed** in 162.59 seconds.
* Disposable SQLite integrity: `ok`.
* Duplicate bucket keys: 0.
* Pending injections: 0.
* Original Phase 11.4 demo SHA-256 unchanged:
  `1823AD36884CE8D3703AB3F6695D61EC34672FA9F3BD8789495F5017F336A158`.
* Production SHA-256 unchanged:
  `FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`.
* No source or frozen detector logic was modified.

The only test warning was the existing pytest-asyncio fixture loop-scope
deprecation warning.

## Remaining limitations

This evidence validates the existing implementation on controlled synthetic
900-second extremes. It does not establish production recall, precision, or
prevalence performance, and it does not validate short-lived or mild
anomalies. The pre-finalization timing gap is documented above and remains
unmodified.
