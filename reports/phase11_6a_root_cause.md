# Phase 11.6A Normal-Operation Alert Root Cause Investigation

## Scope and evidence boundary

This investigation was read-only. No detector thresholds, scoring, baseline
rules, aggregation, source code, production database, or historical database
was changed.

The Phase 11.6 audit's disposable database was removed after the audit, so the
original 728 event rows are not available for row-by-row extraction. The audit
report preserves only the aggregate `728` events and `9,175` flagged samples.
I therefore reproduced the same 22,500-sample disposable market-day protocol
with seed `116002` and classified every event and observation available from
that reproduction. Exact counts vary slightly because
`build_reference_baselines()` uses the current time by default, which changes
the 28-day reference interval boundary.

## Detector and persistence facts

The active detector is CPU-only:

- `CpuAnomalyDetector.evaluate()` reads `sample.cpu_utilization_pct` and
  computes a median/MAD CPU residual in [telemetry/detector.py](../telemetry/detector.py:176).
- Its only point rule is `residual > threshold`; its only sustained rule is a
  positive CPU residual history in [telemetry/detector.py](../telemetry/detector.py:218).
- RAM and TPS are not read by this detector and cannot independently generate
  these anomaly events.
- `worker.process_sample()` evaluates once, updates the baseline only for
  non-anomalous samples, and persists the result in
  [telemetry/worker.py](../telemetry/worker.py:208).
- [telemetry/storage.py](../telemetry/storage.py:1259) stores each flagged
  observation, but one `anomaly_events` row remains active per context.
  Subsequent flagged samples update `last_timestamp_utc`, `sample_count`, and
  `max_anomaly_score` instead of creating another event
  [telemetry/storage.py](../telemetry/storage.py:1282).
- An event closes only after three normal samples
  [telemetry/storage.py](../telemetry/storage.py:1353). Thus event count is
  not flagged-sample count.

## Reproduced complete-day classification

The reproduction processed 22,500 normal samples from 09:15 through 15:30 IST
using seed `116002` and a disposable SQLite database.

| Phase | Samples | CPU mean | CPU stdev | CPU alert observations | Alert rate |
|---|---:|---:|---:|---:|---:|
| opening | 2,700 | 62.539 | 7.120 | 1,848 | 68.44% |
| midday | 16,200 | 50.371 | 4.951 | 3,807 | 23.50% |
| closing | 3,600 | 67.884 | 9.341 | 3,532 | 98.11% |

The direct detector reproduction produced 9,187 flagged observations and 732
coalesced alert episodes. The persisted reproduction produced 729
`anomaly_events` and 9,254 `anomaly_observations`; the small difference is
explained by the moving current-time reference boundary noted above, not by a
different detector path.

Across the persisted reproduction:

- Event starts: 56 opening, 671 midday, 2 closing.
- Flagged observations: 8,054 point-rule and 1,200 sustained-rule.
- Coalesced events: 701 point-rule starts and 28 sustained-rule starts.
- Event sample counts ranged from 1 to 3,249; mean was 12.69.
- Event durations ranged from 1 to 3,272 seconds; mean was 14.41 seconds.

The apparent mismatch between only two closing event starts and 3,532 closing
flagged observations is alert coalescing: a long active event can start in
midday and continue through closing.

Representative reproduced episodes included:

- One closing episode with 3,249 flagged observations, from
  `09:05:28+00:00` through `09:59:59+00:00`.
- An opening episode with 971 observations.
- Multiple midday episodes of 501, 433, 349, 337, and 294 observations.

These are repeated/overlapping observations of the same active context event,
not independent incidents. The persistence layer is behaving as designed; the
large counts are not duplicate database rows.

## Baseline comparison

The reference builder creates only three detector contexts in
[telemetry/detector.py](../telemetry/detector.py:23):

- `weekday_market_session`
- `weekday_off_session`
- `weekend`

It does not create separate CPU baselines for opening, midday, and closing.
The reproduced active baseline had 500 samples, median approximately `51.94%`,
MAD approximately `4.35`, and an initial threshold approximately
`max(2.25 * 4.35, 2.0) = 9.79` percentage points.

The generator correctly labels phase separately but assigns all three market
phases the same `workload_profile = "weekday_market_session"` in
[telemetry/generator.py](../telemetry/generator.py:327). Its active curves are
materially non-stationary:

- Opening mean CPU: approximately `62.5%`, around 10.6 points above the
  reference median.
- Midday mean CPU: approximately `50.3%`, near the reference median.
- Closing mean CPU: approximately `68.0%`, around 16 points above the
  reference median.

The generator's session classification itself is correct:

- 09:15 opening
- 10:00 midday
- 14:30 closing
- 15:30 closed

The defect is the compatibility boundary: the generator supplies a
phase-varying CPU process while the CPU detector uses one baseline for the
whole market day. This is a baseline/session-granularity mismatch, not an
incorrect timestamp classification.

## Closed-market behavior

A focused 300-second check outside market hours used the
`weekday_off_session` context. It generated CPU mean `23.099%`, range
`7.16%–36.51%`, and 11 flagged samples in each of pre-open and post-close
checks. The off-session baseline median was approximately `23.2%`, with a
threshold near `7.9` points.

This shows a secondary sensitivity issue: Gaussian off-session noise with
standard deviation `4.5` occasionally crosses the fixed MAD threshold. It is
not the source of the 728 market-day events, because the Phase 11.6 worker run
started at 09:15 and included no closed-market samples.

## Root-cause classification

1. **Primary — baseline mismatch / detector session granularity**
   - Opening and closing are classified as the same detector context as midday.
   - Their normal CPU means are far above the shared baseline median.
   - The strongest evidence is 68.44% opening and 98.11% closing alert rates.

2. **Secondary — detector behavior interacting with normal generator variance**
   - Point alerts occur when normal CPU noise or the session curve exceeds the
     shared-context MAD threshold.
   - Sustained alerts follow persistent positive residuals.
   - The detector intentionally quarantines flagged values, so the baseline
     cannot quickly learn the unrepresented phase regime.

3. **Secondary — generator model is non-stationary within one profile**
   - The generator's opening/midday/closing curves are deliberate and session
     labelled, not random timestamp corruption.
   - It is not proven that the curves are unrealistic individually; they are
     incompatible with the detector's single active-session baseline.

4. **Not a RAM/TPS alert source**
   - No detector code path uses RAM or TPS for these events.
   - Weak RAM relationships are a realism limitation, but not the cause of
     these alerts.

5. **Not duplicate persistence**
   - `telemetry_samples.timestamp_utc` is unique.
   - Event coalescing intentionally maps many observations to one active event.
   - Repeated observations are real detector flags, not duplicate sample rows.

## Smallest safe correction proposal — approval required

No correction was applied. Because the restrictions prohibit changing detector
baseline rules and prohibit rewriting the generator, the smallest plausible
correction cannot be selected without an explicit design decision:

- **Detector-side option:** make the CPU baseline phase-specific while preserving
  the existing MAD scoring formula. This changes frozen baseline behavior and
  requires company approval.
- **Generator-side option:** make each active phase stationary under the single
  `weekday_market_session` profile. This changes the agreed session workload
  model and may reduce intended market-transition realism; it also requires
  approval.

Do not lower thresholds as a workaround. The evidence supports choosing a
phase/baseline contract first, then validating it on a fresh normal holdout.

## Three most important findings

1. **All available alerts are CPU alerts.** RAM and TPS cannot produce events in
   the current detector.
2. **The dominant cause is phase collapse.** Opening and closing normal CPU
   levels are compared against a single active-session baseline near 52%.
3. **The 728-event figure is coalesced, not duplicated.** Thousands of flagged
   observations are grouped into context-level active events, including
   multi-minute episodes.

## Recommendation

**MORE EVIDENCE REQUIRED — do not change code yet.** The root cause is
confirmed sufficiently to justify a phase-aware detector/generator design
review, but selecting either correction would alter a frozen detector contract
or the canonical telemetry model. Obtain company approval for the chosen
contract, then run a new disposable normal holdout and compare alert rates
before any implementation.
