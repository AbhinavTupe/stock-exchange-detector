# Phase 11.5I Head-to-Head Comparison

## Final status

**Controlled comparison completed with material limitations.**

The shared holdout supports an incident-level comparison, but not a definitive
production decision. It does not demonstrate 98% recall.

## Implementations compared

### Current adaptive statistical detector

The 15-minute detector uses completed 15-minute buckets, 90% coverage, same-session
and exact-slot historical baselines, seven comparable historical buckets, median/MAD
scoring, frozen metric thresholds, and contamination exclusion. The metric thresholds
remain CPU 6.0, RAM 6.0, TPS 5.0, with scale floors CPU 1.0, RAM 1.0, TPS 150.0.

The short-window detector uses completed five-minute windows, independent metric
coverage, historical session/slot baselines, the same explainable median/MAD approach,
and distinct `EARLY_WARNING` decisions. The Phase 11.5G timestamp-continuity and
metric-specific coverage fixes were present.

### Historical Isolation Forest

The reproduced candidate uses:

- scikit-learn `IsolationForest`.
- `n_estimators=200`.
- `max_samples="auto"`.
- `contamination="auto"`.
- `random_state=4102`.
- `StandardScaler` fitted on training features only.
- Validation 99th-percentile score threshold.
- CPU, RAM, log TPS, CPU lags/rolling values/changes, and cyclic time features.

The source is [anomaly_candidates.py](../telemetry/anomaly_candidates.py) and the
historical configuration is preserved in
[phase4_1_candidate_comparison_v1.json](../data/evaluations/phase4_1_candidate_comparison_v1.json).

## Incident-level results

| Detector | TP | FN | Recall | Wilson 95% CI |
|---|---:|---:|---:|---:|
| Isolation Forest | 4 | 6 | 40.0% | 16.8%–68.7% |
| Statistical, confirmed 15-minute only | 6 | 4 | 60.0% | Not calculated separately |
| Statistical, short warnings | 10 | 0 | 100.0% | Not a separate combined result |
| Statistical, combined OR | 10 | 0 | 100.0% | 72.2%–100.0% |

The statistical combined result counts each labelled incident once, even when both a
short warning and a confirmed decision cover it.

## Normal controls

There were 57,600 normal holdout rows.

| Detector/signal | FP rows | TN rows | False-positive rate | Wilson 95% CI |
|---|---:|---:|---:|---:|
| Isolation Forest | 874 | 56,726 | 1.517% | 1.421%–1.620% |
| Statistical 15-minute decisions | 1,200 | 56,400 | 2.083% | 1.970%–2.203% |
| Statistical short-window decisions | 600 | 57,000 | 1.042% | 0.962%–1.128% |

The statistical 15-minute and short-window rows are reported separately. Their union
was not retained by the harness, so a combined statistical FPR is not claimed.

## Confusion matrices

The reliable common unit is incident-level detection:

### Incident-level

| Detector | TP | FN |
|---|---:|---:|
| Isolation Forest | 4 | 6 |
| Statistical combined | 10 | 0 |

Normal controls are sample-level. Therefore a single valid combined TP/FP/TN/FN matrix
cannot be constructed from this run without mixing units. Precision, sample-level
recall, F1, accuracy, and specificity are consequently not reported.

## Breakdown by metric, direction, duration, magnitude, and session

The 10 labelled incidents were:

| Incident | Metric/direction | Duration | Magnitude | Session | IF | Statistical combined |
|---|---|---:|---|---|---|---|
| 1 | CPU HIGH | 1 min | mild | opening | miss | detected |
| 2 | RAM LOW | 3 min | moderate | midday | miss | detected |
| 3 | TPS HIGH | 5 min | extreme | closing | miss | detected |
| 4 | CPU LOW | 5 min | extreme | opening | detected | detected |
| 5 | RAM HIGH | 15 min | mild | midday | miss | detected |
| 6 | TPS LOW | 30 min | moderate | closing | detected | detected |
| 7 | CPU HIGH | 30 min | moderate | opening | detected | detected |
| 8 | RAM LOW | 60 min | extreme | midday | miss | detected |
| 9 | CPU+RAM HIGH | 15 min | extreme | midday | detected | detected |
| 10 | TPS HIGH | 1 min | mild | closing | miss | detected |

Aggregated Isolation Forest incident detection:

- CPU-related: 2/4, including the simultaneous case.
- RAM-related: 1/4, including the simultaneous case.
- TPS: 1/3.
- HIGH direction: 2/6.
- LOW direction: 2/4.
- Opening: 2/3.
- Midday: 1/4.
- Closing: 1/3.

The statistical combined detector detected all 10 categories represented here. This is
an observation from a small controlled holdout, not proof of general superiority.

## Detection latency and operational measurements

The run recorded total harness runtime (approximately 399 seconds), but did not retain
separate detector CPU time, memory, per-sample processing time, detection delay,
early-warning lead time, or duplicate-alert counts. Those metrics are therefore
**missing**, not estimated.

What was observed:

- Statistical short warnings were produced separately from confirmed 15-minute
  decisions.
- Confirmed 15-minute detections accounted for 6 of 10 incidents.
- Short-window warnings covered all 10 incidents in the combined incident matching.
- Isolation Forest was a static batch model and did not adapt its baseline during the
  holdout.

## Answers to the required questions

1. **Higher incident-level recall:** Statistical combined detector, 100% versus
   Isolation Forest 40% on this holdout.
2. **Higher precision:** Not determinable; sample/incident unit-consistent TP and FP
   counts were not retained.
3. **Fewer false positives:** Isolation Forest versus the statistical 15-minute signal
   (874 versus 1,200 normal rows); the short-window statistical signal had fewer
   (600), and the combined statistical union was not measured.
4. **Short-duration reliability:** Statistical short-window warnings detected the
   one-minute, three-minute, and five-minute incidents in this holdout; Isolation
   Forest missed the one-minute CPU/TPS cases and the three-minute RAM case.
5. **Session adaptation:** The statistical detector detected all sampled incidents
   across opening, midday, and closing. Isolation Forest detected 2/3 opening, 1/4
   midday, and 1/3 closing incidents. This favors the statistical detector for this
   dataset, but the sample is small.
6. **Computational efficiency:** Not determined. Separate CPU/memory/per-sample
   measurements were not captured.
7. **Retaining the statistical detector:** Yes, the evidence supports retaining it
   provisionally: it preserves explainable session-specific behavior and had higher
   incident recall in this controlled comparison. The evidence is insufficient to
   claim production superiority or 98% recall.

## Historical versus controlled results

The historical Isolation Forest result was 28/132 incidents (21.21%) with 89 false
positives among 9,544 normal samples. The historical statistical result was 24/30
incidents (80%) with zero false positives across three controls. Those historical
protocols were not directly comparable.

On the new shared holdout, Isolation Forest achieved 4/10 (40%) and the combined
statistical detector achieved 10/10 (100%). The shared result is more comparable, but
the 10-incident holdout is too small for a final reliability claim.

## Limitations and safety

- Only 10 incidents were used; confidence intervals are wide.
- No real exchange telemetry was used.
- Sample-level confusion matrices and precision/F1 were not available.
- Detection latency and resource usage were not measured separately.
- The harness bulk-inserted generated samples rather than invoking
  `worker.process_sample` for every row.
- No Isolation Forest code was added to production.
- No frozen threshold, source implementation, or production/historical database was
  changed.
- The 98% recall target remains unverified.

## Verdict

The controlled evidence favors retaining the current adaptive statistical detector,
especially for short-duration and session-specific anomalies. This is a provisional
evaluation conclusion only. A larger locked holdout with per-sample predictions,
consistent precision/F1 definitions, latency/resource instrumentation, and worker-path
execution is required before declaring either detector definitively superior.
