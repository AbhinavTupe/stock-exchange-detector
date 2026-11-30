# Phase 11.1 — Multi-Metric Detector Validation

**Validation date:** 2026-11-04  
**Scope:** audit and verification only. No detector thresholds, formulas, or
baseline rules were changed.

## Executive result

The Phase 11 detector is implemented as one shared two-sided median/MAD scorer
with independent CPU, RAM, and TPS baselines and decisions. High/low decisions
are persisted on each completed eligible bucket; continuity is recorded but
does not delay the first decision. Focused and complete tests pass, isolated
worker/API runs produced the requested independent decisions, and migration
was tested on a copy of a pre-Phase-11 simulation database.

The synthetic holdout's missed cases are attributable to 30-second events that
do not change a 15-minute median and mild shifts whose directional scores stay
below the selected thresholds. This evidence does not justify lowering
thresholds. It does show the synthetic evaluation is not a substitute for
measured production workloads.

## 1. Implementation audit

- **Shared algorithm:** all three official metric decisions call
  `score_metric_bucket`, using
  `Scale = max(1.4826 × historical MAD, metric-specific floor)` and separate
  high/low scores.
- **Independent metrics:** each metric uses its own target median, historical
  bucket medians, MAD, scale floor, threshold, readiness, scores, and persisted
  status. CPU/RAM/TPS are not combined into one score.
- **Directional decisions:** each metric is independently classified as
  `NORMAL`, `HIGH_ANOMALY`, `LOW_ANOMALY`, `INSUFFICIENT_DATA`, or `WARMING_UP`.
- **Baseline selection:** same market-session phase and exact 15-minute local
  slot; searches 7, 14, then up to 28 prior trading days, selecting at most
  seven valid comparable buckets. The readiness cutoffs are 0–2,
  3–6, and 7+ valid buckets.
- **Baseline exclusions:** weekends/holidays and structurally invalid,
  insufficiently covered, injected, confirmed anomalous, and previously
  anomalous-for-that-metric buckets are excluded. Metric-specific invalid
  samples only affect that metric's eligibility.
- **Completion gate:** the scheduler only processes a bucket after its end
  boundary. A completed bucket that lacks sufficient valid data/history
  receives a readiness status rather than a fabricated anomaly.
- **First decision and continuity:** the first anomaly is persisted immediately
  with count 1 and 900 seconds; consecutive buckets update duration
  independently per metric. A direction change between adjacent anomalous
  buckets does not suppress the decision.
- **Independence:** the synthetic predictions and the worker/API simulation
  confirmed one-metric anomalies leave the other two metrics NORMAL.
- **Compatibility:** the API retains the legacy CPU fields and adds
  `metric_decisions`; the dashboard renders each metric's direction, scores,
  threshold, baseline, readiness, explanation, and duration separately.

No detector-contract violation requiring an algorithm change was found. The
evaluation-report gap was that Phase 11 reported combined HIGH/LOW metrics and
did not enumerate false-negative cases. This phase adds those reports without
changing scoring behavior.

## 2. Scoring configuration and six direction results

The thresholds/floors below are the existing tuning-split selections:

| Metric | Threshold | Scale floor |
|---|---:|---:|
| CPU | 6.0 | 1.0 percentage point |
| RAM | 6.0 | 1.0 percentage point |
| TPS | 5.0 | 150 TPS |

Each direction is evaluated as a separate binary case: the selected direction
is positive; NORMAL and the opposite direction are negative. Mean delay is
averaged over detected true positives and includes the wait for the completed
bucket.

### Holdout by metric and direction

| Case | TP | FP | TN | FN | Precision | Recall | F1 | FPR | Mean delay |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| CPU HIGH | 378 | 0 | 1,125 | 247 | 1.000 | 0.605 | 0.754 | 0.000 | 900 s |
| CPU LOW | 501 | 0 | 1,125 | 124 | 1.000 | 0.802 | 0.890 | 0.000 | 900 s |
| RAM HIGH | 500 | 0 | 1,000 | 250 | 1.000 | 0.667 | 0.800 | 0.000 | 900 s |
| RAM LOW | 375 | 0 | 1,250 | 125 | 1.000 | 0.750 | 0.857 | 0.000 | 900 s |
| TPS HIGH | 375 | 0 | 1,125 | 250 | 1.000 | 0.600 | 0.750 | 0.000 | 900 s |
| TPS LOW | 500 | 0 | 1,125 | 125 | 1.000 | 0.800 | 0.889 | 0.000 | 900 s |

### Session-wise holdout

| Case | Session | TP | FP | TN | FN | Precision | Recall | F1 | FPR | Mean delay |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| CPU HIGH | Opening | 45 | 0 | 135 | 30 | 1.000 | 0.600 | 0.750 | 0.000 | 900 s |
| CPU HIGH | Active trading | 272 | 0 | 810 | 178 | 1.000 | 0.604 | 0.753 | 0.000 | 900 s |
| CPU HIGH | Closing | 61 | 0 | 180 | 39 | 1.000 | 0.610 | 0.758 | 0.000 | 900 s |
| CPU LOW | Opening | 61 | 0 | 135 | 14 | 1.000 | 0.813 | 0.897 | 0.000 | 900 s |
| CPU LOW | Active trading | 360 | 0 | 810 | 90 | 1.000 | 0.800 | 0.889 | 0.000 | 900 s |
| CPU LOW | Closing | 80 | 0 | 180 | 20 | 1.000 | 0.800 | 0.889 | 0.000 | 900 s |
| RAM HIGH | Opening | 60 | 0 | 120 | 30 | 1.000 | 0.667 | 0.800 | 0.000 | 900 s |
| RAM HIGH | Active trading | 360 | 0 | 720 | 180 | 1.000 | 0.667 | 0.800 | 0.000 | 900 s |
| RAM HIGH | Closing | 80 | 0 | 160 | 40 | 1.000 | 0.667 | 0.800 | 0.000 | 900 s |
| RAM LOW | Opening | 45 | 0 | 150 | 15 | 1.000 | 0.750 | 0.857 | 0.000 | 900 s |
| RAM LOW | Active trading | 270 | 0 | 900 | 90 | 1.000 | 0.750 | 0.857 | 0.000 | 900 s |
| RAM LOW | Closing | 60 | 0 | 200 | 20 | 1.000 | 0.750 | 0.857 | 0.000 | 900 s |
| TPS HIGH | Opening | 45 | 0 | 135 | 30 | 1.000 | 0.600 | 0.750 | 0.000 | 900 s |
| TPS HIGH | Active trading | 270 | 0 | 810 | 180 | 1.000 | 0.600 | 0.750 | 0.000 | 900 s |
| TPS HIGH | Closing | 60 | 0 | 180 | 40 | 1.000 | 0.600 | 0.750 | 0.000 | 900 s |
| TPS LOW | Opening | 60 | 0 | 135 | 15 | 1.000 | 0.800 | 0.889 | 0.000 | 900 s |
| TPS LOW | Active trading | 360 | 0 | 810 | 90 | 1.000 | 0.800 | 0.889 | 0.000 | 900 s |
| TPS LOW | Closing | 80 | 0 | 180 | 20 | 1.000 | 0.800 | 0.889 | 0.000 | 900 s |

These are controlled synthetic measurements, not production accuracy claims.
The complete results and session breakdowns are in
[phase11_1_metric_breakdown.json](./phase11_1_metric_breakdown.json).

## 3. False-negative investigation

The holdout contains **1,121** false negatives across the six direction cases:

| Cause | Count | Evidence |
|---|---:|---|
| Anomaly too small relative to normal variability | 746 | The mild +5/-5 CPU, +4/-4 RAM, and +420/-420 TPS shifts move the target median but remain below their selected directional score thresholds. |
| Median dilution due to short-duration injection | 375 | The 30-second CPU/RAM/TPS injections are labeled anomalous but do not alter the 15-minute target median in the evaluator. |

Counts by case: CPU HIGH 247, CPU LOW 124, RAM HIGH 250, RAM LOW 125,
TPS HIGH 250, TPS LOW 125. No misses were attributed to contaminated baseline
history, session/time-slot mismatch, or a direction-classification error.
For each missed case, the JSON records the metric, direction, session, slot,
injected magnitude and duration, historical median/MAD, scale, actual bucket
median, both directional scores, threshold, expected/actual decision, and
reason.

**Label caveat:** the short-event labels describe an injected event interval,
not an anomalous 15-minute median. Since the evaluator leaves the bucket median
unchanged for the 30-second event, these are legitimate misses against
interval-level labels but not evidence that the median scorer should react.
This inflates its reported false-negative count for bucket-median detection.

## 4. Holdout independence assessment

- Tuning seeds are 1–5; holdout seeds are 1001–1005. Target and history values
  are generated separately from these disjoint seed ranges.
- The holdout is not a seed-only split. Its shift magnitudes and durations
  differ; it reverses the single-metric and multi-metric directions and uses a
  30-second event rather than the tuning split's 5-second event.
- Baselines are created from normal session/slot noise before scenario effects
  are applied; injected target events do not contaminate baseline training.
- Scenario categories overlap intentionally (normal, workload change,
  directional severity, sustained/short, independent and combined events).
- Both splits still share the same synthetic Gaussian noise model, fixed
  session/slot reference patterns, generator code, and scenario categories.
  Normal workload changes are simplified and do not model measured
  day-to-day exchange traffic or realistic regime drift. This is not
  real-world generalization evidence.

## 5. Isolated end-to-end verification

The main run used a dedicated temporary database marked
`accelerated_simulation` at 60×. Seven prior trading dates (2026-10-26 through
2026-11-03) were generated through `generate_sample`, persisted through the
normal sample storage helper, and processed into historical buckets. The
actual `run_worker` / `process_sample` loop then generated and persisted target
telemetry; the worker's scheduler completed buckets and ran baseline lookup,
metric scoring, and decision persistence. API responses were fetched from the
same isolated database.

| Target slot (IST) | CPU | RAM | TPS | Verification |
|---|---|---|---|---|
| 09:15 | HIGH_ANOMALY | NORMAL | NORMAL | CPU high independently |
| 09:30 | LOW_ANOMALY | NORMAL | NORMAL | CPU low; CPU consecutive count 2 |
| 10:00 | NORMAL | HIGH_ANOMALY | NORMAL | RAM high independently |
| 10:15 | NORMAL | LOW_ANOMALY | NORMAL | RAM low; RAM consecutive count 2 |
| 10:30 | NORMAL | NORMAL | HIGH_ANOMALY | TPS high independently |
| 10:45 | NORMAL | NORMAL | LOW_ANOMALY | TPS low; TPS consecutive count 2 |
| 11:00 | NORMAL | NORMAL | NORMAL | All-metric normal bucket |
| 11:15 | HIGH_ANOMALY | HIGH_ANOMALY | HIGH_ANOMALY | Three independent simultaneous decisions |

All eight explicitly tested target slots had seven valid same-session,
same-slot baselines. First anomalous buckets had count 1; the adjacent
direction-changing anomaly for each metric had count 2, confirming continuity
does not gate first decisions. The complete worker also evaluated 09:45, for
which this fixture had no historical samples; it returned INSUFFICIENT_DATA as
expected. The isolated database contained 8,100 generated target samples in
the completed target range, 27 metric decision rows across nine completed
slots, and passed `PRAGMA integrity_check`.

Separate actual-worker runs with generated baselines verified all three
metrics returned **INSUFFICIENT_DATA** with two valid historical buckets and
**WARMING_UP** with four. API responses returned HTTP 200 for health,
telemetry, and 15-minute analysis. Legacy CPU fields remained present; the CPU
compatibility status was `ANOMALOUS` for CPU high/low cases and simultaneous
high, while the independent metric decision remained direction-specific.

The served dashboard displayed separate CPU/RAM/TPS statuses, scores,
thresholds, historical medians, readiness, and duration. Screenshots:

- [Simultaneous high decisions](./phase11_1_dashboard_simultaneous_high.png)
- [CPU low decision](./phase11_1_dashboard_cpu_low.png)
- [RAM low decision](./phase11_1_dashboard_ram_low.png)
- [TPS low decision](./phase11_1_dashboard_tps_low.png)

Captured API response details are included in the `end_to_end_verification`
section of the metric breakdown JSON.

## 6. Migration and compatibility

Migration was run only on a copy of the pre-Phase-11
`data/simulation_60x.db`; the original was not migrated. `initialize_database`
added the new columns and `metric_bucket_decisions_15m` table. Before and after
migration, telemetry sample count remained 26,181, bucket count 60, and
legacy CPU decision count 25; the existing CPU decision sample was unchanged.
`PRAGMA integrity_check` returned `ok`. Health, telemetry, and legacy 15-minute
API reads all returned HTTP 200 and the original CPU response fields remained
available.

The migration itself does not backfill per-metric decision rows for old
buckets (the copied database had zero such rows immediately after migration).
New metric decisions were independently persisted and returned by the
end-to-end worker run. Existing live and historical databases were not used
for writes; simulation and migration work remained in isolated temporary
locations. Temporary simulation, readiness, and migration database copies were
removed after evidence capture; source database timestamps remained unchanged.

## 7. Tests

- Focused detector, bucket, storage, API, and evaluation tests:
  **52 passed**, 1 existing Starlette/httpx deprecation warning.
- Required full command, `python -m pytest -q --ignore=data/backups`:
  **249 passed**, 1 existing Starlette/httpx deprecation warning.
- Pylance diagnostics for the changed evaluator and its test: no diagnostics.
- Database integrity: `ok` for the migration copy, main simulation database,
  and both readiness databases.

## 8. Limitations and recommended next action

- Median-based bucket detection cannot detect short events that leave the
  median unchanged; within-bucket detection is not part of this design.
- Holdout distributions are separated, but all inputs remain synthetic and
  share a simplified statistical workload model.
- Existing pre-Phase-11 bucket rows are not automatically backfilled with
  metric decisions by schema migration alone.
- The observed mild-shift misses do not establish that the thresholds are too
  restrictive; lowering them without representative data could increase
  false positives. No threshold or scoring change is recommended from this
  evaluation alone.

**Recommended next action:** evaluate thresholds and labels against an
approved, representative telemetry dataset with independent tuning and
holdout periods. Retain the current scorer and thresholds until that evidence
supports a specific change.
