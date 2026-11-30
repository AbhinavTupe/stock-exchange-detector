# Phase 11.6C Baseline Reference Sufficiency Analysis

## Scope and conclusion

This is a design-only analysis. No source code, configuration, detector rule,
generator, production database, historical database, or baseline state was
modified. Calculations used disposable in-memory calls to the existing
reference generator.

**Recommendation: use a 56-day reference period at the existing 15-minute
sampling interval, subject to approval and a fresh validation run.**

This is the smallest evaluated period that provides practical buffer above the
100-observation requirement for opening and closing while preserving the
existing cadence and avoiding the much larger correlation and computation cost
of one-minute sampling. The exact minimum for the fixed endpoint used here is
46 days, but it has little calendar-boundary margin.

This recommendation does not implement or prove that phase-specific baselines
will meet a target false-positive rate.

## Evidence and calculation method

The existing builder in [telemetry/detector.py](../telemetry/detector.py:53)
uses:

- `REFERENCE_PERIOD_DAYS = 28`;
- `REFERENCE_STEP_MINUTES = 15`;
- `generate_sample()` for each timestamp;
- only `workload_profile` for grouping today;
- a maximum baseline history size of 512 in
  `CpuAnomalyDetector`.

For this analysis, the same deterministic seed (`20261030`), market session
configuration (`09:15-15:30`), and fixed reference endpoint
`2026-11-05T08:44:53+00:00` were used. The existing generator classified
timestamps into opening, midday, closing, weekday off-session, and weekend.

The current 28-day result exactly reproduced the Phase 11.6B counts:

- opening: 60;
- midday: 360;
- closing: 80;
- active total: 500.

The current reference builder does not consult the persisted
`market_calendar_dates` table. It excludes weekends through generator
classification but treats ordinary weekdays as active. The README describes
the 2026 holiday list as user-provided and not independently verified.
Therefore holiday-adjusted estimates below cannot be claimed as exchange-
calendar truth.

## Approach A — increase the reference period

Exact deterministic counts at the fixed endpoint and 15-minute cadence:

| Reference period | Opening | Midday | Closing | Active total | Readiness |
|---:|---:|---:|---:|---:|---|
| 28 days | 60 | 360 | 80 | 500 | opening/closing fail |
| 35 days | 75 | 450 | 100 | 625 | opening fails |
| 42 days | 90 | 540 | 120 | 750 | opening fails |
| 46 days | 102 | 610 | 132 | 844 | all pass for this endpoint |
| 56 days | 120 | 720 | 160 | 1,000 | all pass with buffer |
| 70 days | 150 | 900 | 200 | 1,250 | all pass with larger history |

The exact minimum search found 46 days for this endpoint. That result depends
on weekday placement and partial days at the interval boundaries. A 46-day
window provides only two opening observations above the 100-sample rule in
this calculation, so it is not a robust operational recommendation.

The 56-day period supplies 20 opening and 60 closing observations above the
minimum in this run. It also retains more distinct trading days than 46 days,
which improves coverage of ordinary workload variation without requiring
one-minute samples.

### Calendar and weekday effects

The counts are not simply `days / 7 * 5`. Endpoint alignment and weekends
matter, and holidays would reduce usable trading days if they were applied.
Because the reference builder currently does not load the project market
calendar, the table is a generator-period estimate, not a calendar-certified
observation guarantee.

If a future approved implementation excludes holidays, it must compute
readiness from actual valid samples and either:

1. choose a longer period with a documented buffer; or
2. collect additional historical trading days until every enabled phase has
   100 observations.

It must not weaken the 100-observation rule.

## Approach B — increase sampling frequency

The conceptual samples per weekday are:

| Interval | Opening (45 min) | Midday (270 min) | Closing (60 min) | Active samples/day |
|---:|---:|---:|---:|---:|
| 15 minutes | 3 | 18 | 4 | 25 |
| 10 minutes | about 5 | about 27 | about 6 | about 38 |
| 5 minutes | 9 | 54 | 12 | 75 |
| 1 minute | 45 | 270 | 60 | 375 |

Exact 28-day counts using the current endpoint and generator:

| Interval | Opening | Midday | Closing | Active total |
|---:|---:|---:|---:|---:|
| 15 minutes | 60 | 360 | 80 | 500 |
| 10 minutes | 80 | 540 | 120 | 740 |
| 5 minutes | 180 | 1,080 | 240 | 1,500 |
| 1 minute | 900 | 5,400 | 1,200 | 7,500 |

Thus 10-minute sampling does not make opening ready at 28 days. Five-minute
sampling makes all three phases ready, while one-minute sampling creates a
large volume of highly adjacent observations.

### Statistical quality

More samples are not automatically more independent evidence. The generator
uses smooth session curves plus per-sample random noise. Samples one minute
apart within the same curve are temporally correlated and overrepresent the
same workload regime. This can make the empirical MAD and median appear more
stable without adding equivalent numbers of independent trading days.

- **15 minutes:** best alignment with the existing implementation and least
  redundant within-session evidence.
- **10 minutes:** moderate cost and correlation, but insufficient opening
  coverage at 28 days.
- **5 minutes:** sufficient at 28 days, but roughly three times the active
  sample volume and more correlated points.
- **1 minute:** sufficient by a wide margin, but roughly fifteen times the
  active sample volume and strongly redundant for a robust reference.

The current `BASELINE_WINDOW_SIZE = 512` also limits retained history. At
one-minute cadence, midday and total reference data would be truncated by the
existing deque unless additional behavior were changed. That would make
nominal collection counts differ from the actual scoring history.

## Baseline quality comparison

| Criterion | Longer period, 15 min | Higher cadence, 28 days |
|---|---|---|
| Opening sufficiency | 46 days minimum; 56 recommended | 5 min required among tested options |
| Independent trading-day coverage | Better | Unchanged |
| Within-day correlation | Lower | Higher as cadence increases |
| Unusual-day sensitivity | More days observed | Mostly more points from same days |
| Recent-regime sensitivity | Lower as period grows | Higher only through more same-day points |
| Memory at existing 512 cap | Predictable | 5/1 min phases can be truncated |
| Compatibility with current builder | Small period constant change | Step and reference volume change |
| Restart format | Same state shape after approved key migration | Same shape, but larger histories/cost |
| Calendar uncertainty | More exposed to holidays | Still present |
| Runtime cost | Approximately proportional to days | Approximately proportional to cadence |

Approach A better addresses the actual data shortage: too few distinct
opening/closing trading days. Approach B mainly increases repeated
measurements within the same days.

## Recommended strategy

### Primary recommendation

Use **56 calendar days at 15-minute cadence**, with phase-specific reference
contexts and the existing 100-valid-observation readiness rule once those
contexts are approved for implementation.

Expected observations for the fixed endpoint:

- opening: 120;
- midday: 720 collected, with at most 512 retained under the existing history
  cap;
- closing: 160.

If the approved market-calendar policy excludes holidays, readiness must be
checked from actual reference rows. The implementation should extend the
window or collect further valid trading days if any phase remains below 100.

### Why not 46 days?

It is the mathematical minimum for this endpoint, but opening reaches only 102
observations. A different endpoint alignment or holiday exclusion can remove
that margin. It is suitable as a lower-bound calculation, not as the safest
operational setting.

### Why not 5-minute sampling?

It reaches sufficiency at 28 days, but uses substantially more correlated
observations and does not add independent trading days. It should be retained
as a fallback if a hard 28-day recency requirement is imposed, not selected
without evidence that the shorter period is required.

### Is combining both justified?

Not initially. Combining 56 days with 5-minute or 1-minute sampling increases
cost and redundancy without addressing a demonstrated need. A combination
could be justified only if calendar exclusion leaves 56 days insufficient or
if a future analysis shows that phase distributions require denser sampling.

## Required implementation changes in the next phase

No implementation was performed here. If approved, the next phase must
coordinate:

1. `telemetry/detector.py`
   - phase-aware context keys;
   - phase-aware reference grouping;
   - a fixed, documented reference period;
   - explicit valid-count readiness reporting.
2. `telemetry/storage.py`
   - state-versioned phase-keyed baseline persistence;
   - safe initialization rather than copying the old mixed baseline;
   - immutable treatment of existing events and observations.
3. `telemetry/worker.py`
   - startup seeding/loading of the approved phase state.
4. Replay/evaluation harnesses and tests
   - use the same reference policy and context keys.

Thresholds, scoring, readiness minimum, aggregation, injection exclusion, and
the generator must remain unchanged.

## Acceptance criteria

Before any reliability claim:

1. The reference builder reports actual valid counts per phase and every
   enabled phase has at least 100.
2. Counts are verified with the approved market-calendar policy.
3. No phase falls back to the mixed active baseline.
4. Median/MAD/threshold/scoring outputs are unchanged for a fixed phase history.
5. Injected high, low, and normal-valued samples do not enter reference or
   runtime baseline state.
6. Phase histories, quarantine, residual histories, timestamps, and
   configuration round-trip across restart.
7. Existing stored decisions remain unchanged and queryable.
8. A disposable multi-day normal holdout reports per-phase sample and grouped
   alert rates.
9. A locked anomaly holdout reports incident recall and detection delay.
10. Existing frozen 15-minute, API, persistence, injection, and duplicate-alert
    tests remain passing.

## Limitations

- The project calendar source is user-provided and explicitly not independently
  verified.
- The current reference builder does not apply the persisted market calendar.
- Counts are synthetic generator counts, not real exchange observations.
- Temporal independence was not estimated from empirical autocorrelation in
  this design phase.
- No phase-specific detector was implemented or evaluated here.

## Final recommendation

1. **Recommended strategy:** 56-day reference period at 15-minute cadence.
2. **Expected observations:** 120 opening, 720 midday collected (512 retained
   under the current cap), and 160 closing for the fixed endpoint.
3. **Can all three reach 100?** Yes under the current weekday-only generator
   for 56 days; this must be rechecked after any approved holiday exclusion.
4. **Required changes:** phase-aware detector keys/reference grouping, versioned
   state initialization and persistence, worker startup compatibility, and
   updated tests/evaluation harnesses.
5. **Next-phase gate:** do not implement until the period/calendar policy and
   state migration boundary are approved.

