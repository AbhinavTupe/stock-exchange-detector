# Phase 11.7 Shared vs Session-Specific Baseline Comparison

## Scope and verdict

This report compares the existing shared weekday market CPU context with the
implemented opening/midday/closing contexts on the available deterministic
synthetic evaluation. It is not an independent or production holdout.

**Result: phase-specific baselines reduce total flagged samples in this
comparison, but they do not establish acceptable detector reliability.**
Normal-operation false-positive rates remain above the provisional 5% target,
and midday false positives rise. The evidence supports keeping the
phase-specific implementation for further evaluation, not declaring it
production-ready or superior overall.

## Setup

- Synthetic schedule: canonical continuous market day, 09:15–15:30 IST.
- Normal case: one 22,500-sample day, seed `116002`.
- Injected case: three 10-second CPU=95 incidents.
- Phase contexts use the approved 56-day, 15-minute calendar-filtered
  synthetic reference.
- Phase-specific reference counts: opening 111, midday 666 (512 retained for
  scoring), closing 148.
- Scoring formulas and configured thresholds were held constant between
  versions.

The phase-specific baseline distribution values at the comparison endpoint
were:

| Context | Median CPU | MAD | Dynamic threshold |
|---|---:|---:|---:|
| Opening | 60.40 | 7.52 | 16.92 |
| Midday | 49.955 | 3.23 | 7.27 |
| Closing | 63.985 | 6.645 | 14.95 |

Threshold values are consistent with the existing `2.25 × MAD` threshold
rule. This table describes the synthetic reference, not measured exchange
behavior.

## Results

| Measure | Shared baseline | Phase-specific | Change |
|---|---:|---:|---:|
| Normal flagged samples | 9,359 / 22,500 | 8,183 / 22,500 | 1,176 fewer (12.6%) |
| Alert episode starts | 721 | 974 | 253 more |
| Detected injected 10-second incidents | 3 / 3 | 3 / 3 | No difference |
| First detection for injected incidents | Immediate | Immediate | No difference |

Normal flagged samples by phase:

| Phase | Shared baseline | Phase-specific | Difference |
|---|---:|---:|---:|
| Opening | 1,909 | 1,468 | -441 |
| Midday | 3,914 | 4,419 | +505 |
| Closing | 3,536 | 2,296 | -1,240 |

Separately, the fixed-seed evaluation test measured 281 false positives among
3,000 normal samples (9.37%). Five seeds measured 1,415 among 15,000 (9.43%).
The fixed-seed opening/midday/closing subset measured 168/500, 8/500, and
31/500 false positives respectively. These evaluation populations differ
from the single-day comparison above and should not be combined.

## Interpretation

- The change is consistent with the hypothesized shared-baseline mismatch:
  opening and closing flags fell in the one-day comparison.
- It did not improve every phase: midday flags rose by 505.
- Fewer flagged samples did not mean fewer alert episodes. Separate context
  grouping increased episode starts in the comparison.
- All three severe injected incidents were detected by both versions; this
  small test does not distinguish incident-level recall.
- The measured normal false-positive rate remains above the provisional
  acceptance threshold. The phase-specific approach therefore needs further
  normal-operation investigation and locked validation.

No evidence here supports a 98% recall claim, a production-rate estimate, or a
claim that the session-specific change alone solves normal-operation alerts.

## Recommendation

Retain the phase-specific implementation in the evaluation branch and proceed
to an independent evaluation with locked calibration and holdout periods.
Stratify false positives by phase and transition, include sufficiently many
normal trading days and independent anomaly incidents, and report incident-
and sample-level metrics separately. Do not adjust frozen scoring or
thresholds using holdout results. Reconsider production rollout if the
provisional normal false-positive target remains unmet.
