# Phase 11.2 — Detector Configuration Freeze Record

**Status:** configuration recorded unchanged after audit.  
**Effective date:** 2026-11-04.

## Frozen detection behavior

All three metrics use the same two-sided median/MAD scoring method, but each
has an independent same-session, exact-15-minute-slot history, metric-specific
baseline median/MAD, scale, threshold, scores, readiness, and official
decision. There is no combined cross-metric score.

For each metric:

`Scale = max(1.4826 × historical MAD, metric-specific scale floor)`

`High score = (target bucket median - historical median) / Scale`

`Low score = (historical median - target bucket median) / Scale`

The metric is `HIGH_ANOMALY` or `LOW_ANOMALY` when the corresponding score
reaches its own threshold; otherwise it is `NORMAL`. Low and high outcomes are
independently persisted. The official evaluation is for completed 15-minute
buckets; consecutive anomaly tracking does not gate the initial decision.

## Frozen thresholds and scale floors

| Metric | Threshold | Scale floor |
|---|---:|---:|
| CPU | 6.0 | 1.0 percentage point |
| RAM | 6.0 | 1.0 percentage point |
| TPS | 5.0 | 150 TPS |

## Frozen baseline policy

- Search prior valid trading days for the same market session and exact local
  15-minute slot.
- Expand the search through 7, then 14, then at most 28 prior trading days.
- Require at least 7 valid comparable metric buckets for `BASELINE_READY`.
- 0–2 valid buckets: `INSUFFICIENT_DATA`; 3–6: `WARMING_UP`; 7 or more:
  `BASELINE_READY`.
- Exclude weekends, holidays, incomplete or contaminated buckets, injected
  buckets, confirmed anomalous buckets, and metric-specific invalid samples.
  Metric eligibility is independent.
- Preserve opening, active-trading, and closing session boundaries.

## Evaluation evidence

The Phase 11.1 synthetic holdout results remain the baseline report:

| Case | TP | FP | TN | FN | Precision | Recall | F1 | FPR | Phase 11.1 reported delay |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| CPU HIGH | 378 | 0 | 1,125 | 247 | 1.000 | 0.605 | 0.754 | 0.000 | 900 s* |
| CPU LOW | 501 | 0 | 1,125 | 124 | 1.000 | 0.802 | 0.890 | 0.000 | 900 s* |
| RAM HIGH | 500 | 0 | 1,000 | 250 | 1.000 | 0.667 | 0.800 | 0.000 | 900 s* |
| RAM LOW | 375 | 0 | 1,250 | 125 | 1.000 | 0.750 | 0.857 | 0.000 | 900 s* |
| TPS HIGH | 375 | 0 | 1,125 | 250 | 1.000 | 0.600 | 0.750 | 0.000 | 900 s* |
| TPS LOW | 500 | 0 | 1,125 | 125 | 1.000 | 0.800 | 0.889 | 0.000 | 900 s* |

`*` 900 seconds was hard-coded from the bucket duration, not computed from
event-start and detection timestamps. See
[phase11_2_detection_delay_audit.md](./phase11_2_detection_delay_audit.md).

## Known limitations retained in the freeze

- The 746 mild-shift false negatives have 900-second duration but score below
  their configured threshold. No threshold or scale-floor change is justified
  by synthetic evidence.
- The 375 30-second events are labeled anomalous by interval but leave the
  15-minute median unchanged; they are not equivalent to sustained
  bucket-median anomalies.
- The 600-second synthetic events are modeled by applying the full effect to
  the target median, rather than recalculating the median of mixed normal and
  anomalous samples. Their reported results may overstate real aggregation
  effects.
- The holdout has different seeds and scenario parameters from tuning, but
  both share a deterministic generator, Gaussian noise model, fixed reference
  patterns, and overlapping scenario categories. This is not independent
  real-world validation.
- Synthetic results do not establish production accuracy.
- The additive schema migration does not backfill per-metric decision rows for
  pre-Phase-11 buckets.

No detector formula, threshold, scale floor, baseline rule, or 15-minute
aggregation behavior was changed during Phase 11.2. Keep this configuration
unchanged until evidence from representative telemetry with independent tuning
and holdout periods supports a reviewed change.
