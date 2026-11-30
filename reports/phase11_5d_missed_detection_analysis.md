# Phase 11.5D Missed Detection Analysis

## Scope and evidence

This is a read-only analysis of the nine false negatives in the Phase 11.5C
evaluation. The primary evidence is
[`phase11_5c_reliability_evaluation.md`](./phase11_5c_reliability_evaluation.md)
and
[`phase11_5c_reliability_evaluation.json`](./phase11_5c_reliability_evaluation.json).
The JSON retains scenario definitions, bucket summaries, persisted decisions,
baseline values, scores, thresholds, readiness, and selected counts.

Phase 11.5C evaluated 36 scenario cases: 27 true positives, 9 false
negatives, 0 false positives, and 90 true negatives. Recall was 75.0%; this
does not establish the requested 98% target. The evaluation used completed
15-minute decisions and a disposable database.

## Frozen behavior relevant to the misses

The implementation inspected was
[`telemetry/bucket_analysis.py`](../telemetry/bucket_analysis.py),
[`telemetry/bucket_scoring.py`](../telemetry/bucket_scoring.py),
[`telemetry/anomaly_15m.py`](../telemetry/anomaly_15m.py), and
[`telemetry/worker.py`](../telemetry/worker.py). The relevant frozen rules are:

* A bucket represents 900 seconds and is aggregated by metric median.
* A bucket must meet the configured 90% coverage and have no invalid or
  duplicate samples to be complete.
* Injected buckets are contaminated and cannot become historical baseline
  observations.
* Baselines use the same session and exact local slot, with seven comparable
  eligible buckets required for `BASELINE_READY`.
* The robust scale is `max(1.4826 * MAD, metric floor)`.
* Scores are two-sided: `(target median - baseline median) / scale` for HIGH
  and the inverse for LOW.
* Frozen thresholds are CPU 6.0, RAM 6.0, and TPS 5.0.
* The target is scored only after a completed eligible 15-minute bucket is
  finalized.

## Case-by-case analysis

The numeric target and baseline values below are the persisted Phase 11.5C
values. An empty score means that no score was validly produced.

| Case | Expected anomaly and measured target | Decision evidence | Root cause classification |
|---|---|---|---|
| `cpu_high_mild_sustained` | CPU HIGH, mild; 900 samples, 100% coverage; target median 70.0%, baseline median 65.595%, baseline MAD 0.135%, scale 1.0% | HIGH score 4.405, threshold 6.0; `BASELINE_READY`, 7 selected buckets; `NORMAL` | **Threshold/sensitivity limitation.** The complete bucket and ready baseline worked. The measured shift was below the frozen CPU threshold. No aggregation or readiness failure was shown. |
| `cpu_high_moderate_short` | CPU HIGH, moderate; 300 samples over five minutes; target median 90.0%; bucket coverage 33.333% | `INSUFFICIENT_DATA`, selected count 0, no baseline median/MAD/score | **Aggregation/duration limitation.** The five-minute event occupied only one third of the 15-minute bucket. It was not a complete target decision, so the baseline comparison was not reached. |
| `cpu_low_moderate_short` | CPU LOW, moderate; 300 samples over five minutes; target median 10.0%; coverage 33.333% | `INSUFFICIENT_DATA`, selected count 0, no score | **Aggregation/duration limitation.** Same incomplete-bucket mechanism as the preceding CPU short case. The low direction was not evaluated by the official scorer. |
| `ram_high_moderate_short` | RAM HIGH, moderate; 300 samples over five minutes; target median 90.0%; coverage 33.333% | `INSUFFICIENT_DATA`, selected count 0, no score | **Aggregation/duration limitation.** The RAM value was extreme in the populated portion, but the official target remained an incomplete 15-minute bucket. |
| `ram_low_moderate_short` | RAM LOW, moderate; 300 samples over five minutes; target median 15.0%; coverage 33.333% | `INSUFFICIENT_DATA`, selected count 0, no score | **Aggregation/duration limitation.** The low event was not lost through RAM scoring; it never produced an eligible completed target bucket. |
| `tps_high_gradual` (first bucket) | Expected TPS HIGH, moderate gradual case; first target median 3500 TPS; baseline median 4378.5 TPS, MAD 17.5 TPS, scale 150 TPS | HIGH score -5.857, LOW score 5.857, threshold 5.0; `BASELINE_READY`, 7 buckets; decision `LOW_ANOMALY` | **Evaluation/ground-truth issue with directional scoring.** The first gradual step was below its selected baseline, so the frozen two-sided scorer correctly reported LOW, not HIGH. The second bucket (target 6000 TPS; baseline 4556 TPS; HIGH score 9.627) was correctly `HIGH_ANOMALY`. This is not evidence that the first bucket was missed by the detector; it is a mismatch between the case label and the observed direction at that stage. |
| `tps_high_mild_sustained` | TPS HIGH, mild; 900 samples, 100% coverage; target median 3500 TPS, baseline median 3061 TPS, baseline MAD 9 TPS, scale 150 TPS | HIGH score 2.927, threshold 5.0; `BASELINE_READY`, 7 selected buckets; `NORMAL` | **Threshold/sensitivity limitation.** The bucket and baseline were valid. The 439 TPS shift did not reach the frozen TPS threshold after the 150 TPS scale floor. |
| `tps_high_moderate_short` | TPS HIGH, moderate; 300 samples over five minutes; target median 6000 TPS; coverage 33.333% | `INSUFFICIENT_DATA`, selected count 0, no score | **Aggregation/duration limitation.** The populated portion did not meet the completed-bucket requirement. |
| `tps_low_moderate_short` | TPS LOW, moderate; 300 samples over five minutes; target median 800 TPS; coverage 33.333% | `INSUFFICIENT_DATA`, selected count 0, no score | **Aggregation/duration limitation.** The official scorer did not receive an eligible target bucket or baseline comparison. |

## Cross-case findings

### Aggregation and duration

Six of nine misses are the six five-minute cases. Each has 300 samples in a
900-sample bucket and 33.333% coverage. The evidence shows
`INSUFFICIENT_DATA`, zero selected historical observations, and no score. This
is a deliberate consequence of completed-15-minute aggregation and coverage
eligibility, not a persistence or API defect. The event values were present in
the populated samples, but the current official unit cannot issue a valid
15-minute decision for them.

### Threshold and metric behavior

Two complete, ready cases were below threshold:

* CPU: score 4.405 versus 6.0, with a 1.0 percentage-point scale floor.
* TPS: score 2.927 versus 5.0, with a 150 TPS scale floor.

The absence of false positives in this evaluation is useful evidence against
an unqualified threshold reduction, but it does not prove that lower
thresholds would preserve precision on production prevalence or broader normal
market fluctuations. It also does not isolate whether the TPS floor,
threshold, or the scenario magnitude is the best tuning lever.

### Direction and gradual movement

The gradual TPS case has two completed buckets. Its first bucket is lower than
the selected baseline and is classified `LOW_ANOMALY`; the second bucket is
higher and is classified `HIGH_ANOMALY`. The first expected HIGH label
therefore does not describe the first observed deviation. The later HIGH
movement was detected. This case should not be used as evidence for weakening
directional scoring.

### Baseline/readiness and pipeline integrity

The two mild sustained misses were `BASELINE_READY` with seven selected
observations. The gradual case was also ready with seven observations. The six
short cases were unready because the target bucket was incomplete; the
evidence does not show a shortage or contamination error in an otherwise valid
target. Phase 11.5C found no injection persistence failure, duplicate bucket,
wrong slot mapping, contaminated completed bucket, or API decision mismatch.

## Root-cause totals

| Classification | Cases | Count |
|---|---|---:|
| Aggregation/duration limitation | six moderate short cases | 6 |
| Threshold or sensitivity limitation | CPU mild sustained; TPS mild sustained | 2 |
| Evaluation/ground-truth issue with directional scoring | first bucket of TPS gradual case | 1 |
| Baseline/readiness limitation as an independent defect | none demonstrated | 0 |
| Other implementation defect | none demonstrated | 0 |

## Overall conclusion

The misses are concentrated in requirements the frozen detector was not
designed to satisfy: sub-15-minute detection and moderate deviations that do
not cross the frozen robust-score thresholds. The evidence supports design
improvements, but it does not identify a safe threshold or aggregation change
that can be claimed to produce 98% recall without new holdout validation.

No source, configuration, database, historical data, or existing report was
changed in this phase.

