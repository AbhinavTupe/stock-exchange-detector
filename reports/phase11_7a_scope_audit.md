# Phase 11.7A — Strict Implementation Scope Audit

## Executive conclusion

**Phase 11.7 changed the one-second CPU diagnostic detector. It did not change
the authoritative 15-minute detector or the five-minute early-warning
detector.**

The current authoritative 15-minute path is session-aware: it compares a
completed bucket against historical buckets with the same market phase and
local 15-minute slot. It does not use the Phase 11.7 synthetic 56-day,
15-minute-sampled reference, the 100-observation requirement, or the
`weekday_market_opening/midday/closing` detector histories. It has separate
historical-bucket readiness and scoring rules.

The five-seed results are valid only as deterministic, synthetic,
sample-level results for the one-second CPU diagnostic path. They are not a
head-to-head or independent holdout evaluation of the authoritative
15-minute detector. The reported **9.43% normal sample false-positive rate**
exceeds the 5% target. The evaluation does not calculate unique persisted
alert events for the normal samples.

**Acceptance: do not accept Phase 11.7 as a change to the authoritative
15-minute detector.** It may be accepted narrowly as a session-specific
baseline change to the diagnostic detector, subject to the known false-positive
limitation and the team's intended scope. No production-reliability or 98%
recall claim is supported.

## 1. Actual detector execution paths

### One-second CPU diagnostic detector

`telemetry.worker.run_worker()` constructs `CpuAnomalyDetector` from
`build_reference_baselines()`, evaluates each generated one-second sample in
`process_sample()`, and updates the per-context baseline only for eligible,
non-anomalous, non-injected samples. In the worker startup message it is
explicitly called the **per-second diagnostic** detector.

Phase 11.7 applies to this path:

- `telemetry.detector.workload_context_key()` maps market `session_phase` into
  `weekday_market_opening`, `weekday_market_midday`, or
  `weekday_market_closing`.
- `build_reference_baselines()` generates synthetic CPU reference observations
  over `REFERENCE_PERIOD_DAYS = 56` using `REFERENCE_STEP_MINUTES = 15`.
- It filters dates against the supplied market calendar, checks valid CPU
  values and complete date coverage, and sets readiness only at
  `MINIMUM_BASELINE_SAMPLES = 100`.
- `CpuAnomalyDetector.evaluate()` and `update_baseline()` use those per-context
  histories for one-second CPU diagnostics. The detector’s existing CPU
  scoring and threshold logic are separate from the bucket scorer.

These are synthetic generated reference values, not 56 days of observed
historical telemetry.

### Authoritative 15-minute detector

The worker's analysis scheduler calls `process_completed_bucket_windows()`
after a 15-minute boundary. That path:

1. Filters candidate dates through persisted `market_calendar_dates`.
2. Aggregates each completed 15-minute target bucket.
3. Builds historical CPU and per-metric baselines.
4. Scores the CPU bucket and CPU, RAM, and TPS metric decisions.
5. Persists results in `official_bucket_decisions_15m` and
   `metric_bucket_decisions_15m`.

The official reference is not `build_reference_baselines()`. CPU and each
metric select up to seven valid historical buckets with the same
`session_phase` **and** `slot_start_local`, scoped to the same data origin.
Candidate dates come from the preceding trading dates, searching configured
7/14/28-day steps, with a maximum of 28 candidate trading dates. The target
must meet completeness, calendar, contamination, and data-quality criteria.
Readiness requires seven comparable historical buckets, not 100 per-second
observations.

CPU, RAM, and TPS use two-sided median/MAD scoring on bucket medians. Current
default metric configurations are CPU 6.0 with a 1.0 scale floor, RAM 6.0
with a 1.0 floor, and TPS 5.0 with a 150 TPS floor. CPU's official score
configuration is also independently environment-configurable. The metric
decisions and the CPU official decision are persisted separately.

**Conclusion:** the current official 15-minute detector is session-aware by
phase and exact local slot. The Phase 11.7 changes did not give it the
56-day/100-observation reference; the source files implementing 15-minute
aggregation and scoring are outside the Phase 11.7 changed-file manifest.

### Five-minute early-warning detector

The worker scheduler also calls `process_completed_short_windows()`.
`evaluate_short_window()` evaluates CPU, RAM, and TPS over completed
five-minute windows. It uses session phase and the corresponding local
five-minute slot to select comparable windows from prior calendar-approved
trading dates. Its baseline is at most seven same-slot five-minute medians
found within a 28-trading-day lookback; it requires 90% target coverage and
seven historical windows for `BASELINE_READY` (fewer than three is
`INSUFFICIENT_DATA`). It does not use the 56-day/15-minute reference or
100-observation readiness.

These results are stored in `short_window_decisions` and served through
`/api/telemetry/early-warnings`. Consecutive same-direction early warnings can
also be marked as confirmed drift. This detector is separate from the
authoritative 15-minute decision.

### Persisted anomaly events and dashboard alerts

The `anomaly_events` table is written by `save_sample_and_detection()` when a
one-second `CpuAnomalyDetector` result is anomalous. Flagged samples are
recorded in `anomaly_observations`; event rows group repeated diagnostic
samples per workload context until the recovery rule closes the event.

The API endpoint `/api/anomaly-events` reads this table, and the dashboard
fetches that endpoint to render its event/alert panel. Thus the dashboard's
persisted event panel is driven by the **one-second CPU diagnostic detector**,
not by `official_bucket_decisions_15m`. The dashboard separately fetches
`/api/telemetry/15m` and `/api/telemetry/early-warnings` for official bucket
analysis and early warnings.

## 2. Scope matrix

| Requirement | One-second CPU diagnostic | Authoritative 15-minute | Five-minute early warning |
|---|---|---|---|
| Opening/midday/closing baseline | Yes; distinct detector context histories | Yes; historical data selected by `session_phase` and exact local slot | Yes; prior five-minute windows selected by phase and local slot |
| Phase 11.7 change | **Yes** | No | No |
| 56-calendar-day reference | **Yes** | No; up to 28 prior trading dates searched | No; 28 prior trading dates searched |
| 15-minute synthetic reference sampling | **Yes** | No; target buckets are 15 minutes, historical reference is stored bucket data | No; reference is historical five-minute windows |
| 100-observation readiness | **Yes** | No; seven comparable bucket medians | No; seven prior windows, plus 90% target coverage |
| Market-calendar filtering | **Yes**, during synthetic reference construction | **Yes**, persisted calendar gates trading buckets and reference dates | **Yes**, persisted trading-date list gates windows and reference |
| Persisted in `anomaly_events` | No | No | No |
| Dashboard surface | Per-second diagnostic event panel | 15-minute analysis panel | Early-warning panel |

“Opening/midday/closing baseline” in the official and five-minute paths means
phase-aware **same-slot** comparison, not a single aggregate baseline for an
entire phase.

## 3. Five-seed evaluation validity

### Normal evaluation

`run_multi_seed_evaluation()` runs the deterministic normal evaluation for
five seeds: 21027–21031. Each seed has six named contexts, each with 500
consecutive one-second samples generated from a fixed timestamp anchor:

- Three weekday market samples: opening, midday, and closing.
- One weekday off-session sample.
- One Saturday and one Sunday sample.

That is 3,000 normal samples per seed and **15,000 total**. The market-session
contexts are short contiguous slices (500 seconds each per seed), not complete
sessions or trading days. Normal flags are counted sample-by-sample; the
implementation labels all generated samples in this normal evaluation as
non-injected normal controls.

The report and test record **1,415 flagged samples / 15,000 = 9.4333%**.
This is above, and therefore does not satisfy, the 5% target. It is a
synthetic, sample-level false-positive rate for the one-second diagnostic
detector, not an estimate of official 15-minute false-positive performance.

### Injected incidents

The separate incident evaluator tests CPU-only **positive** deviations of
5, 15, and 30 points for one and 20 one-second samples. Each condition is run
in the six contexts; across five seeds that gives 30 incidents per
magnitude-duration condition (180 total across the six conditions). Incident
CPU is based on the detector baseline median plus the requested magnitude,
capped at 100. RAM/TPS anomalies, low-direction incidents, and 5-/15-minute
incident decisions are not evaluated here.

An incident is counted as detected if at least one sample in it is flagged.
The tests report, for +15 points over 20 seconds, 30/30 incidents detected
across five seeds, with 599/600 incident samples flagged and average first
detection delay of 1/30 second in the evaluation's reported aggregation.
This is a narrow synthetic scenario, not general incident recall.

### Event counts and delay

`_count_alert_groups()` estimates groups from incident sample-flag sequences
using the configured three-consecutive-normal recovery rule. It does **not**
write to or count unique rows in `anomaly_events`. The five-seed normal
false-positive summary does not calculate grouped normal alert events.
Therefore prior references to grouped alerts in the evaluation must not be
interpreted as counts of unique persisted/dashboard events.

Detection delay is the first flagged sample's zero-based offset within an
injected incident, reported in sample/second units. Mean delay is calculated
over detected incidents only; misses do not contribute a delay. The
five-seed figures do not measure latency through the scheduler, persistence,
API, or dashboard.

### Independence and applicability

The evaluation uses fixed synthetic seeds, a shared synthetic generator, and
separately constructed normal and incident runs. It is deterministic regression
evidence, not a locked independent holdout. Its results apply to the
one-second CPU diagnostic detector only. They do not validate the current
official 15-minute or five-minute detector.

## 4. Phase 11.7 test modifications

The Phase 11.7 validation manifest identifies these test files as modified or
added:

- `tests/test_detector.py`
- `tests/test_detector_evaluation.py`
- `tests/test_detector_session_baselines.py` (new)
- `tests/test_demo_injection.py`
- `tests/test_experimental_signal.py`
- `tests/test_intraday_experiment.py`
- `tests/test_session_variability_experiment.py`
- `tests/test_simulation_mode.py`

The current evaluation tests explicitly assert the normal false-positive
target failure (`1415/15000 > 5%`) rather than treating that target as passed.
They also assert measured incident and phase-specific results. These current
assertions do not conceal the recorded false-positive result.

**Historical assertion-diff limitation:** the workspace available for this
audit is not a Git repository, and no pre-Phase-11.7 copies of these test files
were available to compare. The changed-file manifest identifies the tests but
does not provide before/after assertion diffs. It is therefore not possible
to certify that no assertion was removed, weakened, or changed merely to
unblock tests. No claim about that historical intent is made.

## 5. Requirements remaining incomplete

1. The 5% normal false-positive target is not met by the five-seed
   one-second-detector evaluation.
2. There is no independent locked holdout validation for the one-second
   detector, official 15-minute detector, or five-minute early-warning
   detector in the Phase 11.7 validation evidence.
3. The Phase 11.7 implementation did not change the official 15-minute
   detector. If Phase 11.7 was intended to implement 56-day/100-observation
   baselines in that detector, that requirement remains unimplemented; its
   current same-slot seven-bucket design is a different behavior.
4. Normal unique persisted `anomaly_events` counts and end-to-end scheduler/API
   detection latency are not measured by the five-seed evaluation.
5. The evaluation does not cover full-day/session distributions, low-direction
   incidents, RAM/TPS anomalies, or the 5-minute and 15-minute detector
   outcomes.
6. Pre/post test assertion integrity cannot be established without a
   version-controlled diff or original test snapshots.

## Files and evidence examined

- `telemetry/detector.py`
- `telemetry/worker.py`
- `telemetry/storage.py`
- `telemetry/bucket_analysis.py`
- `telemetry/bucket_scoring.py`
- `telemetry/short_window.py`
- `telemetry/api.py`
- `dashboard/dashboard.js`
- `telemetry/evaluation.py`
- `tests/test_detector_evaluation.py`
- Phase 11.7 changed-file/test manifest and validation results in
  `reports/phase11_7_validation.json`

This was a read-only audit. No source, tests, configuration, or databases were
modified. Only the two requested audit reports were created.
