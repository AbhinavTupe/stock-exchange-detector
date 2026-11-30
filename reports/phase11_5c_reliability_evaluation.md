# Phase 11.5C Anomaly Detection Reliability Evaluation

## Final verdict: INCONCLUSIVE

The frozen detector was evaluated on a fresh disposable copy:

`C:\Users\abhin\AppData\Local\Temp\phase11_5c_reliability_evaluation.db`

No source code, detector configuration, production database, or Phase 11.5A/
11.5B evidence was modified.

The evaluation does **not** support the requested >=98% recall target.

## Evaluation design

The existing generator, metric injection mechanism, `worker.process_sample`,
15-minute finalizer, baseline selector, scoring implementation, persistence
layer, and API were reused. Every generated sample passed through
`worker.process_sample`; buckets and decisions were created by the existing
finalizer.

The dataset contained 36 scenario cases:

* CPU, RAM, and TPS.
* HIGH and LOW directions.
* Mild, moderate, and extreme sustained cases.
* Six 5-minute moderate short-duration cases.
* Six gradual two-step cases.
* Six normal controls.
* Independent deterministic seeds and timestamps.

The primary unit was one completed 15-minute metric decision. Scenario-level
labels were not inflated by counting repeated samples as independent cases.

## Overall confusion matrix

| TP | FN | FP | TN | Recall | 95% recall CI | Precision | FPR |
|---:|---:|---:|---:|---:|---|---:|---:|
| 27 | 9 | 0 | 90 | 75.0% | 58.9%–86.3% | 100% | 0% |

Detection delay for detected sustained cases was one completed bucket:
**900 seconds**.

## Metric-wise results

| Metric | TP | FN | FP | TN | Recall | 95% recall CI |
|---|---:|---:|---:|---:|---:|---|
| CPU | 9 | 3 | 0 | 30 | 75.0% | 46.8%–91.1% |
| RAM | 10 | 2 | 0 | 30 | 83.3% | 55.2%–95.3% |
| TPS | 8 | 4 | 0 | 30 | 66.7% | 39.1%–86.2% |

## Direction, session, magnitude, and duration

| Breakdown | TP | FN | Recall |
|---|---:|---:|---:|
| HIGH | 12 | 6 | 66.7% |
| LOW | 15 | 3 | 83.3% |
| Opening | 6 | 3 | 66.7% |
| Active trading | 15 | 6 | 71.4% |
| Closing | 6 | 0 | 100% |
| Mild | 4 | 2 | 66.7% |
| Moderate | 17 | 7 | 70.8% |
| Extreme | 6 | 0 | 100% |
| Short, 5 minutes | 0 | 6 | 0% |
| Sustained | 16 | 2 | 88.9% |
| Gradual | 11 | 1 | 91.7% |

The confidence intervals are Wilson 95% intervals. They are wide because the
evaluation has a finite number of scenario cases and controlled synthetic
prevalence.

## False-negative investigation

All nine misses were inspected individually:

| Case | Result | Evidence-based cause |
|---|---|---|
| CPU HIGH mild sustained | `NORMAL`, score 4.405, threshold 6 | Mild deviation below frozen threshold |
| CPU HIGH moderate short | `INSUFFICIENT_DATA` | Five-minute event did not produce a valid comparable completed baseline decision |
| CPU LOW moderate short | `INSUFFICIENT_DATA` | Same short-duration/insufficient-baseline limitation |
| RAM HIGH moderate short | `INSUFFICIENT_DATA` | Same short-duration/insufficient-baseline limitation |
| RAM LOW moderate short | `INSUFFICIENT_DATA` | Same short-duration/insufficient-baseline limitation |
| TPS HIGH gradual, first bucket | `LOW_ANOMALY`, score 5.857 | First gradual step was classified by its observed direction relative to the selected baseline; later step was correctly HIGH |
| TPS HIGH mild sustained | `NORMAL`, score 2.927, threshold 5 | Mild deviation below frozen threshold |
| TPS HIGH moderate short | `INSUFFICIENT_DATA` | Five-minute event did not produce a valid comparable completed baseline decision |
| TPS LOW moderate short | `INSUFFICIENT_DATA` | Same short-duration/insufficient-baseline limitation |

No evidence indicated an injection persistence failure, duplicate bucket,
incorrect slot mapping, contaminated completed bucket, or API decision mismatch.
These are expected limitations of a completed-15-minute median detector and
the frozen readiness/scoring rules, not implementation defects demonstrated by
this evaluation.

## Pipeline reconciliation

For the evaluated database:

1. Generated samples were produced by the existing generator.
2. Samples were persisted through `worker.process_sample`.
3. Completed buckets were produced by `process_completed_bucket_windows`.
4. Same-session/exact-slot baselines were selected.
5. Scores were independently recalculated from persisted median/MAD values.
6. Metric decisions were persisted independently for CPU, RAM, and TPS.
7. API checks returned status 200 and found every evaluated bucket.
8. No API/database bucket presence mismatch was found.

The machine-readable evidence contains the complete scenario definitions,
seeds, bucket observations, decisions, scores, group breakdowns, and missed
case records:

[phase11_5c_reliability_evaluation.json](./phase11_5c_reliability_evaluation.json)

## Configuration and safety

The retained evaluation evidence contains matching before/after detector
configuration snapshots. Frozen thresholds, scale floors, median/MAD scoring,
aggregation, baseline selection, readiness, and eligibility rules were not
changed.

* SQLite integrity: `ok`
* Duplicate bucket keys: `0`
* Pending injections: `0`
* Original Phase 11.4 demo SHA-256 unchanged:
  `1823AD36884CE8D3703AB3F6695D61EC34672FA9F3BD8789495F5017F336A158`
* Production SHA-256 unchanged:
  `FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`

## Regression results

Focused command:

`python -m pytest -q tests\test_demo_injection.py tests\test_multi_metric_detection.py tests\test_bucket_analysis.py tests\test_bucket_scoring.py tests\test_15m_api.py tests\test_demo_replay.py`

Result: **60 passed in 51.58 seconds**.

Full command:

`python -m pytest -q --ignore=data/backups`

Result: **263 passed in 262.62 seconds**.

The only warning was the existing pytest-asyncio fixture loop-scope
deprecation warning.

## Conclusion and smallest next action

The result is **INCONCLUSIVE**, not PASS and not FAIL:

* It fails the >=98% recall target.
* It does not demonstrate a detector implementation defect.
* Extreme sustained anomalies were detected reliably, while short and mild
  events were frequently not detectable under the frozen 15-minute design.

The smallest next action is a separately approved product decision: define
whether short/mild events should be considered out of scope for this
15-minute detector, or authorize a future design change to provide an
additional earlier signal. No such change was made in Phase 11.5C.
