# Phase 11.6B Session-Specific Baseline Design Audit

## Scope and conclusion

This is a design-only audit. No source code, configuration, detector
thresholds, generator behavior, production database, historical database, or
stored decision was modified.

**Recommendation: APPROVE DESIGN REVIEW, BUT DO NOT IMPLEMENT YET.**

The evidence supports replacing the single active-session CPU baseline with
phase-specific baseline contexts. It does not yet support claiming that this
change will solve all false alerts. The current reference period does not
provide enough observations for every proposed phase context under the existing
100-sample readiness rule, and a state migration/holdout plan must be approved
first.

## Current architecture

### Context construction

`workload_context_key()` in [telemetry/detector.py](../telemetry/detector.py:43)
returns only `workload_profile`. The generator emits:

- `weekday_market_session` for opening, midday, and closing;
- `weekday_off_session` outside configured market hours;
- `weekend` on weekends.

The generator separately emits `session_phase`, but the current CPU detector
does not use it as a key. This is why all three market phases share one
baseline.

### Reference construction

`build_reference_baselines()` in
[telemetry/detector.py](../telemetry/detector.py:53) samples the preceding
28 days every 15 minutes and groups values by the three `REFERENCE_CONTEXTS`.
The resulting active baseline contains 500 observations, but those observations
mix opening, midday, and closing CPU behavior.

### Runtime learning

`CpuAnomalyDetector.evaluate()` in
[telemetry/detector.py](../telemetry/detector.py:176) selects the history by
the context key, then computes the existing median, MAD, threshold, residual,
score, and sustained-residual rule. `update_baseline()` at
[telemetry/detector.py](../telemetry/detector.py:282) updates only the selected
context and excludes flagged or injected samples. The 60-sample quarantine,
minimum 100 ready samples, and existing formulas are preserved by this design.

### Persistence and restart

`seed_detector_state()` in [telemetry/storage.py](../telemetry/storage.py:1085)
seeds one row per context. `detector_state.context_key` is the primary key.
Runtime histories, quarantine, residuals, timestamps, and configuration are
persisted by `save_sample_and_detection()` and restored by
`load_detector_runtime_state()` in [telemetry/storage.py](../telemetry/storage.py:1108).

Alert grouping is also keyed by context in `anomaly_alert_state`, so changing
the detector context changes alert grouping boundaries. Existing
`anomaly_events` and `anomaly_observations` must remain immutable.

## Proposed architecture

### Phase-keyed contexts

Use a canonical context key derived from both workload profile and
`session_phase`:

| Generator state | Proposed detector context |
|---|---|
| weekday + opening | `weekday_market_opening` |
| weekday + midday | `weekday_market_midday` |
| weekday + closing | `weekday_market_closing` |
| weekday off-session | `weekday_off_session` |
| weekend | `weekend` |

The key function must validate that a weekday market sample has one of the
three supported phases. Invalid or missing phase data should fail explicitly,
not silently fall back to a shared active baseline. Off-session and weekend
contexts remain separate.

The generator already provides the required phase marker; changing the
generator is not required.

### Unchanged detector mathematics

Each phase context uses the existing:

- median expected CPU;
- MAD and `2.25 * MAD` threshold with the existing floor;
- positive residual score and scale;
- 12-sample sustained-residual rule;
- 60-sample quarantine;
- 100-sample readiness requirement;
- injected-sample exclusion;
- gap handling and restart persistence.

Only the history selected by the context key changes. Threshold lowering,
formula changes, scoring changes, aggregation changes, and readiness weakening
are explicitly out of scope.

### Historical reference sufficiency

Using the current 28-day period, 15-minute cadence, and the fixed reference
seed, the measured counts are:

| Proposed context | Reference observations |
|---|---:|
| weekday market opening | 60 |
| weekday market midday | 360 |
| weekday market closing | 80 |
| weekday off-session | 1,420 |
| weekend | 768 |

Therefore, opening and closing would be unready under the existing minimum of
100 samples. The design must not silently score them using insufficient
history.

The recommended reference policy is to retain the 100-sample readiness rule and
extend the historical reference horizon or reference collection until every
enabled phase context has at least 100 valid observations. The exact horizon
must be fixed and approved before implementation; it changes the reference
dataset and historical compatibility. A 28-day phase split is not sufficient.

Until a phase reaches readiness, `evaluate()` must retain the existing
no-alert warm-up semantics. It must not fall back to the mixed
`weekday_market_session` baseline, because that would reintroduce the defect.

### Session transitions

At 09:15, 10:00, and 14:30, the next sample selects a different context. Each
context has independent:

- baseline history;
- quarantine;
- trusted residual history;
- suspect residual history;
- last-evaluation timestamp.

This prevents opening residuals from extending into midday and prevents a
closing shift from contaminating midday state. The existing >60-second gap
clearing behavior remains per context. A context switch alone should not be
treated as a data gap or anomaly.

### Injection and contamination safety

The existing worker ordering remains valid:

1. evaluate the sample;
2. update baseline only when not anomalous and not injected;
3. persist state and observation/event data.

Injected samples remain excluded from every phase context's baseline and
quarantine. Regression tests must inject in each phase, including a normal
valued injected sample, to verify that the ground-truth marker does not alter
scoring but still prevents baseline learning.

## Comparison with the current shared baseline

| Property | Current shared active context | Proposed phase contexts |
|---|---|---|
| Normal opening/closing representation | Mixed with midday | Separate |
| Current reference readiness | 500 mixed samples | 60/360/80 at current horizon; two unready |
| CPU residual interpretation | Compares phase trend to mixed median | Compares phase to its own distribution |
| Session transition state | One shared active history | Independent histories |
| Injection exclusion | Existing behavior | Same behavior per phase |
| Scoring/threshold formula | Frozen | Unchanged |
| Existing event grouping | One active event per shared context | One active event per phase context |
| Restart | Existing shared keys | Requires compatible state migration |
| Historical decisions | Existing rows remain readable | Must not be rewritten |
| Main risk | Demonstrated false alerts | Sparse reference and migration compatibility |

Phase-specific baselines directly address the measured opening and closing
mean shifts, but they do not prove that normal noise, bursts, gradual drift, or
off-session tails will have acceptable alert rates. A fresh normal holdout is
required.

## Exact implementation surfaces

If approved, the smallest implementation would require coordinated changes to:

1. [telemetry/detector.py](../telemetry/detector.py)
   - `REFERENCE_CONTEXTS`
   - `workload_context_key()`
   - `build_reference_baselines()`
   - no change to median/MAD/scoring/readiness formulas
2. [telemetry/storage.py](../telemetry/storage.py)
   - `seed_detector_state()`
   - additive state-version or migration handling
   - preserve existing event/observation rows
3. [telemetry/worker.py](../telemetry/worker.py)
   - startup seeding/loading compatibility and explicit state version policy
4. [telemetry/demo_replay.py](../telemetry/demo_replay.py) and evaluation
   harnesses
   - construct and restore the same phase-keyed state
5. Tests:
   - [tests/test_detector.py](../tests/test_detector.py)
   - [tests/test_generator.py](../tests/test_generator.py)
   - relevant restart, injection, API, and evaluation tests.

The generator itself should not be changed for this design.

## Migration and compatibility risks

- **Existing runtime state:** old `weekday_market_session` history is mixed.
  It cannot be copied into all three phase baselines without contaminating them.
  A fresh phase-keyed reference state is safer than automatic duplication.
- **Stored decisions:** existing `anomaly_events` and
  `anomaly_observations` were generated under the old context contract and must
  remain historical records. New decisions need an explicit detector-version
  or state-version boundary.
- **Alert grouping:** phase-specific keys can close or split alerts at phase
  transitions. This is desirable for attribution but changes event semantics.
- **Restart:** all phase histories and their associated residual/quarantine
  state must round-trip identically. Partial migration could create warm-up
  behavior or accidental shared state.
- **Reference horizon:** extending the horizon changes the baseline source
  population and must be fixed before comparing results with prior evaluations.
- **Sparse phases:** with only 28 days, opening and closing cannot reach the
  current readiness requirement. Enabling them early would violate frozen
  readiness behavior.
- **Historical tests:** tests and fixtures that assert the literal
  `weekday_market_session` key will need versioned expectations, not silent
  rewrites.

## Required tests and acceptance criteria

Before implementation is accepted:

1. Reference construction returns the expected phase keys and reports counts.
2. Every enabled phase has at least 100 valid reference samples before scoring.
3. A phase with fewer than 100 samples remains warm-up and cannot alert.
4. Identical CPU values are evaluated independently in opening, midday, and
   closing contexts.
5. Session transitions do not carry residual, suspect, or quarantine state
   across phases.
6. Injected high, low, and normal-valued samples do not enter the relevant
   phase baseline or quarantine.
7. Baseline, residual, quarantine, timestamp, and configuration state survives
   restart byte-for-byte/behaviorally.
8. Existing stored decisions remain unchanged and queryable.
9. Alert grouping is deterministic within a phase and has explicit transition
   semantics.
10. A disposable multi-day normal holdout measures per-phase flagged-sample
    rate, grouped-event rate, and transition behavior.
11. Existing frozen 15-minute detector tests and unrelated API/persistence
    tests remain green.
12. A locked anomaly holdout verifies recall and detection delay without
    tuning on the holdout.

Suggested provisional acceptance gates are zero missing/duplicate state rows,
zero injected baseline contamination, exact restart equivalence, and a
documented per-phase normal alert rate. No numerical alert-rate target should
be declared until company approval sets it.

## Safety decision

**Not safe to implement immediately.** The architecture is technically
coherent and is the smallest change that aligns baseline granularity with the
existing session model, but it changes detector context keys, reference
construction, runtime state, and alert grouping. Company approval is required
for:

- phase-specific detector baselines;
- the reference horizon/collection policy needed to reach 100 samples;
- state-version and migration behavior;
- interpretation of alerts across session transitions.

After approval, implement in a disposable branch/database first and run the
acceptance tests plus independent normal/anomaly holdouts. Do not claim that
separate baselines solve the reliability problem until those measurements are
available.
