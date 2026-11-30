# Phase 11.5D Improvement Design

## Decision context

Phase 11.5C measured 27/36 detected cases (75.0% recall), with 0 false
positives in 90 normal controls. The nine misses were six incomplete
five-minute cases, two below-threshold complete cases, and one first-step
gradual case whose observed direction contradicted its HIGH label. The 98%
recall objective is not achieved and must be assessed by a later independent
evaluation.

This document is design-only. It does not change the frozen detector,
configuration, database, historical data, aggregation, readiness, or
eligibility behavior.

## Prioritized proposals

### P0 — Add an explicitly separate short-window early signal

**Problem solved.** The six five-minute cases cannot produce an official
15-minute decision because they yield only 33.333% bucket coverage. Waiting for
the existing bucket to complete makes short-lived incidents invisible to the
official detector.

**Smallest effective approach.** Add a separate, clearly labelled early-signal
path based on a shorter fixed window (for example, five minutes) that uses the
same metric-specific direction, baseline slot, robust-score principles, and
conservative completeness requirement. Keep the existing 15-minute decision
unchanged. Do not treat an early signal as an official 15-minute bucket or
allow its contaminated data into the baseline. A confirmation/retraction state
should distinguish an early indication from a confirmed 15-minute anomaly.

**Expected benefit.** Directly addresses the demonstrated duration gap and can
reduce detection delay for incidents that end before 15 minutes. It would
cover CPU, RAM, and TPS rather than adding a CPU-only exception.

**Risks and trade-offs.** Short windows have fewer observations and are more
sensitive to ordinary market fluctuation, transient spikes, and noisy TPS.
They can increase false positives and alert volume. They also add state and
must define behavior at session boundaries, missing samples, overlapping
windows, and repeated alerts.

**Complexity.** Medium. The existing aggregation and scoring helpers can be
reused, but persistence/API/dashboard semantics and focused tests are needed.
No new infrastructure or dependency is required.

**Testing.** Use a new disposable, independently generated holdout containing
5-minute CPU/RAM/TPS HIGH and LOW incidents, normal controls, partial coverage,
session transitions, and incidents that continue into a 15-minute bucket.
Measure recall, precision, false-positive rate, alert duplication, and delay
separately for early and confirmed signals. Verify contaminated windows never
enter historical baselines.

**Frozen behavior / approval.** Requires company approval because it adds a
new detector signal and changes observable detection behavior. It must not
silently replace the frozen 15-minute result.

### P1 — Add a gradual-deviation companion check without changing two-sided scoring

**Problem solved.** A gradual movement can have an early stage whose direction
differs from the eventual scenario label. The TPS evidence shows the first
bucket was genuinely below baseline and the next was above it; the current
scorer already detects each direction independently.

**Proposed approach.** First correct the evaluation contract so each step is
labelled by its measured direction and the acceptance rule allows direction
changes. If product requirements also require detecting a slow drift before it
crosses the single-bucket threshold, add a separate confirmation-aware
multi-bucket trend signal using consecutive same-slot completed buckets. Keep
the existing HIGH/LOW score and status unchanged; require persistence of
direction and a minimum effect size before emitting a drift indication.

**Expected benefit.** Avoids incorrectly counting correctly classified LOW
behavior as a HIGH false negative and can provide earlier warning for genuine
gradual drift.

**Risks and trade-offs.** Normal intraday movement can look like a trend.
Direction reversals and session transitions can create churn. Trend state adds
memory and alert lifecycle complexity.

**Complexity.** Low for the evaluation-label correction; medium for a
production companion signal.

**Testing.** Re-run the gradual matrix with signed labels for every bucket;
include monotonic HIGH, monotonic LOW, reversal, flat, and normal market
controls. Evaluate direction accuracy, confirmation delay, false-positive
rate, and behavior at session boundaries.

**Frozen behavior / approval.** Label correction does not require detector
approval. A production drift signal changes frozen behavior and requires
company approval.

### P1 — Conduct metric-specific sensitivity calibration on a fresh holdout

**Problem solved.** CPU mild sustained scored 4.405/6.0 and TPS mild sustained
scored 2.927/5.0 while both had ready baselines. These are demonstrated
moderate-sensitivity gaps, but the current sample is too small to justify
lowering thresholds or floors.

**Proposed approach.** Compare threshold and scale-floor candidates per metric
on a locked, prevalence-aware holdout that contains normal fluctuation,
mild/moderate/extreme anomalies, both directions, all sessions, and
contamination/readiness cases. Select a change only if it improves recall
while meeting predeclared precision and false-positive limits. Prefer a
metric-specific configuration change over changing the shared scoring formula.

**Expected benefit.** Could recover complete, below-threshold anomalies without
altering aggregation or baseline selection.

**Risks and trade-offs.** Lower thresholds or floors increase sensitivity to
ordinary market variation and can reduce precision. Calibration against the
same scenarios would overfit and is not acceptable evidence.

**Complexity.** Low to medium for configuration; high enough validation effort
to establish safety.

**Testing.** Independent train/calibration/holdout split, confidence intervals,
per-metric and per-session breakdowns, and regression tests for existing
extreme and normal controls. Require no unapproved change to frozen values
during this design phase.

**Frozen behavior / approval.** Any threshold or scale-floor change requires
company approval. No such change is recommended before independent evidence.

### P2 — Improve observability and evaluation semantics

Record explicit reason codes such as `INCOMPLETE_TARGET_BUCKET`,
`BELOW_THRESHOLD`, and `OPPOSITE_SIGNED_DEVIATION`; retain signed deviation
and effective scale in evaluation output; and separate “not actionable under
the current contract” from “detector did not identify the expected direction.”
This is low risk and useful for future analysis, but it does not increase
recall by itself.

## Recommended minimal design

Do not alter the frozen 15-minute detector in place. The smallest behavior
change that addresses the largest demonstrated failure class is an optional,
separate short-window early signal with conservative completeness and
confirmation semantics. In parallel, correct gradual-case ground truth and
run independent sensitivity calibration before considering any threshold or
scale-floor change.

## Implementation sequence

1. Obtain approval for the new signal and define whether it is advisory or
   actionable.
2. Freeze an independent evaluation protocol and acceptance thresholds for
   recall, precision, false-positive rate, duplicate alerts, and delay.
3. Implement and test the short-window signal in disposable data only, while
   preserving the existing 15-minute path.
4. Correct signed gradual labels and evaluate drift/reversal cases.
5. Run the independent holdout evaluation.
6. Only with passing results, seek separate approval for production rollout.
7. Calibrate CPU/RAM/TPS thresholds or floors only if the holdout demonstrates
   a net benefit within the approved precision and false-positive limits.

## Acceptance criteria for a future implementation

* The existing frozen 15-minute decisions remain byte-for-byte behaviorally
  compatible for existing scenarios.
* Short-window decisions are explicitly distinguished from confirmed
  15-minute decisions.
* No incomplete or injected observation is admitted to any historical
  baseline.
* Recall, precision, false-positive rate, and delay are reported with
  confidence intervals on a fresh independent holdout.
* The 98% recall target is not claimed unless that evaluation demonstrates it.
* Normal market controls, session boundaries, missing data, direction changes,
  and repeated/overlapping incidents are covered.

## Final recommendation

**MORE EVIDENCE REQUIRED.** The evidence supports a specific minimal design
(a separate conservative short-window early signal), but it does not support
claiming 98% recall or safely changing thresholds/floors. Company approval is
required for the short-window signal, any trend signal, and any threshold or
scale-floor change because each alters frozen detector behavior. Correcting
the evaluation labels and adding reason-code observability do not alter
detector behavior.

