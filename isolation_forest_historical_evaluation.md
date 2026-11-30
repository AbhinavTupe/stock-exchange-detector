# Isolation Forest Historical Evaluation

## Scope and conclusion

This is a read-only consolidation of the available workspace artifacts and conversation
history. No source code, database, notebook, or existing evaluation artifact was
modified, and no new experiment was run.

**Isolation Forest was implemented and executed in the Phase 4.1 candidate-comparison
evaluation.** The surviving executed artifact is:

`data/evaluations/phase4_1_candidate_comparison_v1.json`

The recalled figures of 1,800 reference readings, 1,750 usable readings, 900 target
readings, 37 CPU flags, 10 injected anomalies, and 27 unmarked readings were **not
found** in the available workspace files, reports, scripts, terminal outputs, or
retrieved conversation history. They must not be treated as results of this project’s
confirmed Isolation Forest evaluation.

## Confirmed model configuration

Implementation: `telemetry/anomaly_candidates.py`, class
`IsolationForestCandidate` (around lines 176-213).

- Library: `scikit-learn`
- Preprocessing: `sklearn.preprocessing.StandardScaler`
- Model: `sklearn.ensemble.IsolationForest`
- `n_estimators=200`
- `max_samples="auto"`
- `contamination="auto"`
- `random_state=4102`
- `n_jobs=1`
- Anomaly score: negative of `model.score_samples(...)`
- Threshold: calibrated from the validation score distribution at the 99th percentile
  using `calibrated_upper_threshold`; this is a one-percent target validation false
  positive rate.
- The model is fitted once and remains static during holdout scoring.

The evaluation constructs the candidate in
`telemetry/evaluation_phase41.py` around lines 246-265 and validates that holdout
data was not used for model or threshold selection.

### Features

The Isolation Forest feature vector is CPU-first and multivariate:

- Current CPU.
- Current RAM.
- `log1p(throughput_tps)`.
- Four cyclic time/day features: sine and cosine of intraday and weekly position.
- Prior CPU lags: 1, 5, and 15 samples.
- Rolling CPU means over the prior 5 and 15 samples.
- Prior CPU changes: lag-1 minus lag-2 and lag-1 minus lag-6.
- Current CPU change relative to lag-1, lag-5, and lag-15.

The feature construction is in `telemetry/anomaly_candidates.py` around lines 36-105.
Although the model is multivariate, its explicit metric inputs are CPU, RAM, and TPS;
the lag, rolling, change, and time features are CPU/context derivatives.

## Dataset and protocol

The report identifies the source as synthetic `NSE_SIM` reference data, not measured
exchange telemetry. The source is `data/reference_v2/samples.csv`, verified through its
manifest/hash by the Phase 4.1 evaluator.

The split is chronological by Asia/Kolkata local calendar day:

| Cohort | Samples | Local-date information |
|---|---:|---|
| Training | 27,360 | 2026-09-28 through before 2026-10-17 |
| Validation | 8,640 | through before 2026-10-23 |
| Holdout | 9,544 | 2026-10-23 through 2026-10-29 inclusive |

Fifteen warm-up rows are excluded from feature scoring. The confirmed artifact does not
describe an 1,800/1,750/900 split.

### Holdout normal data

The Isolation Forest normal holdout contains 9,544 observations:

- False positives: **89** (10 closing, 1 opening, 45 weekday off-session, 33 weekend,
  0 midday).
- True negatives: **9,455**, calculated as 9,544 minus 89.
- Sample false-positive rate: **89 / 9,544 = 0.9327%**.

This is a valid normal-control FP/TN calculation because both counts use individual
normal holdout observations.

### Controlled injected incidents

The evaluator creates CPU-increase incidents in the holdout, with unchanged RAM/TPS
context. It reports five incidents per eligible session/magnitude/duration cell, with
two duration forms (`1_samples` and `20_samples`) and magnitudes `+5`, `+15`, and
`+30`. Weekend has two eligible incidents in the recorded schedule.

Aggregated across all recorded cells:

- Incident cases: **132**
- Detected incident cases: **28**
- Undetected incident cases: **104**
- Incident-level detection rate: **28 / 132 = 21.21%**
- Incident samples represented by injected intervals: **1,386**
- Flagged injected samples: **212**

The incident-level result is the appropriate recall-like measure for this evaluator,
because the report counts one incident once. The result is not a recall estimate for
the current adaptive detector and is not directly comparable to the later Phase 11.5
24/30 result without protocol harmonization.

Representative Isolation Forest incident results:

| Session | Magnitude | Duration | Incidents | Detected | Detection rate |
|---|---:|---|---:|---:|---:|
| closing | +5 | 1 sample | 5 | 0 | 0% |
| closing | +5 | 20 samples | 5 | 0 | 0% |
| closing | +15 | 20 samples | 5 | 3 | 60% |
| closing | +30 | 20 samples | 5 | 5 | 100% |
| midday | +15 | 20 samples | 5 | 1 | 20% |
| midday | +30 | 20 samples | 5 | 5 | 100% |
| opening | +5 | 20 samples | 5 | 1 | 20% |
| opening | +15 | 20 samples | 5 | 5 | 100% |
| weekday off-session | +5, +15, +30 | 1 or 20 samples | 30 | 0 | 0% |
| weekend | all recorded cells | 1 or 20 samples | 24 | 0 | 0% |

The complete per-session/per-magnitude/per-duration values are in
`data/evaluations/phase4_1_candidate_comparison_v1.json` under
`holdout_incidents.isolation_forest`.

## Confusion matrix and metrics

There is **no single valid combined confusion matrix** in the artifact because normal
results are counted as individual samples while injected results are counted both as
incidents and as incident samples. Combining those units would produce misleading
precision or accuracy.

The valid partial matrices are:

### Normal observation matrix

| | Predicted normal | Predicted anomaly |
|---|---:|---:|
| Normal observation | TN = 9,455 | FP = 89 |

### Incident matrix

| | Detected | Missed |
|---|---:|---:|
| Injected incident | TP = 28 | FN = 104 |

Confirmed calculations:

- Incident detection rate: **28 / (28 + 104) = 21.21%**
- Normal-control false-positive rate: **89 / (9,455 + 89) = 0.9327%**

Not calculated because the required unit-consistent counts are unavailable:

- Precision.
- Accuracy.
- F1-score.
- A combined TP/FP/TN/FN matrix.

In particular, `28 / (28 + 89)` must not be presented as precision: 28 is an
incident-level count while 89 is a normal sample-level count.

## Validation calibration results

The Isolation Forest validation cohort contained 8,640 normal samples:

- Threshold: `0.6181105850272668`
- Validation false positives: **86**
- Validation false-positive rate: **86 / 8,640 = 0.9954%**

This confirms the intended calibration behavior, not holdout performance.

## Ground truth and labels

The Phase 4.1 evaluator assigns ground truth by construction:

- Normal holdout rows are controls and should not be flagged.
- Injected incident windows are marked by the evaluator’s scenario schedule.
- Incident detection is counted when a model flag occurs within the injected window;
  the report also records detection delay and sample detection rate.

This is stronger than an unlabelled retrospective dataset, but it remains synthetic
and scenario-defined. The artifact does not provide a row-level exported label file
with a complete unified TP/FP/TN/FN table suitable for precision, accuracy, and F1
across one common unit.

## Limitations and observed problems

1. **Synthetic data only.** The README and report explicitly state that the data is
   `NSE_SIM`, not actual exchange telemetry.
2. **Very low incident recall.** Only 28 of 132 controlled incidents were detected.
3. **Session dependence.** Many small or moderate incidents, off-session incidents,
   and weekend incidents were missed.
4. **Short-event weakness.** One-sample incidents were almost universally missed.
5. **False positives.** The holdout produced 89 normal-sample false positives, with
   the highest listed session rate in closing: 10/274 = 3.65%.
6. **Feature scope.** The candidate is CPU-first; RAM and TPS are contextual features,
   not separate metric-specific Isolation Forest models.
7. **Contamination handling.** The Phase 4.1 artifact reports a static model and zero
   injected update attempts/accepts during holdout. This prevents adaptive retraining
   contamination in that protocol, but it does not prove that the original reference
   CSV contains no naturally anomalous or mislabeled training rows.
8. **No production integration.** This candidate comparison did not replace the
   frozen production detector and did not select a winner.
9. **Metric incompleteness.** Precision, accuracy, and F1 were not reported for a
   valid common unit.
10. **Recalled figures unverified.** No available evidence supports the 1,800/1,750/
    900/37/10/27 recollection.

## Evidence sources

### Primary executable implementation

- `telemetry/anomaly_candidates.py`
  - `feature_vector` and `feature_matrices`: feature construction.
  - `IsolationForestCandidate`: scaler, model, scoring, calibration, prediction.
- `telemetry/evaluation_phase41.py`
  - chronological split and dataset validation.
  - candidate fitting/calibration.
  - normal holdout, incident, transition, and contamination measurements.

### Primary executed result

- `data/evaluations/phase4_1_candidate_comparison_v1.json`
  - `protocol`: source, split, sample counts, synthetic protocol, contamination guards.
  - `validation_calibration.isolation_forest`.
  - `holdout_normal.isolation_forest`.
  - `holdout_incidents.isolation_forest`.
  - `holdout_transition_false_positives.isolation_forest`.
  - `baseline_contamination.isolation_forest`.

### Tests

- `tests/test_anomaly_candidates.py`
  - feature behavior and lag-history checks.
  - fit/calibrate/predict smoke coverage.
- `tests/test_evaluation_phase41.py`
  - report-shape and protocol validation fixtures.

### Documentation

- `README.md`, Phase 4.1 section around the documented command and protocol.
- `reports/phase11_4_regression_isolation_audit.md`, which confirms later regression
  testing and that the audit itself performed no writes. It does not provide the
  recalled 1,800/1,750/900/37/10/27 Isolation Forest evaluation.

### Conversation-history search

The available conversation-history search found no prior Ariviti turn containing the
recalled figures or an additional Isolation Forest evaluation. Search results did
confirm the Phase 4.1 implementation discussion, but no separate notebook or terminal
transcript with those figures was available.

## Missing information

The following cannot be recovered from the available evidence:

- A notebook name or standalone notebook implementing the recalled experiment.
- A terminal output containing 1,800/1,750/900/37/10/27.
- A unified row-level label table.
- Unit-consistent precision, accuracy, and F1.
- A complete per-sample TP/FP/TN/FN export for the controlled incident evaluation.
- Any real-market or production Isolation Forest evaluation.

## Bottom line for comparison

The confirmed Isolation Forest experiment was real, reproducible from its preserved
Phase 4.1 artifact, and used a carefully separated chronological synthetic protocol.
Its confirmed incident detection rate was **21.21% (28/132)**, with a **0.9327%**
normal-observation false-positive rate. Precision and F1 are unavailable on a valid
common unit. These results should not be compared to the current adaptive detector’s
historical **80% (24/30)** recall as if they were the same evaluation protocol; a
future comparison would require a shared, independently labelled holdout and common
incident-counting rules.
