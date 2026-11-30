# Phase 11.7 Session-Specific Baseline Implementation

## Verdict

**PASS WITH LIMITATIONS.** Phase-specific CPU reference contexts, calendar
filtering, readiness persistence, and restart-safe state handling are
implemented and covered by tests. Existing scoring formulas and thresholds
remain unchanged. Validation does **not** establish production reliability:
normal-operation false positives remain above the provisional 5% target.
Neither the 98% recall target nor production readiness is claimed.

## Implementation

Weekday market samples are now keyed by both workload profile and
`session_phase`:

| Workload phase | Detector context |
|---|---|
| Opening, 09:15–10:00 IST | `weekday_market_opening` |
| Midday, 10:00–14:30 IST | `weekday_market_midday` |
| Closing, 14:30–15:30 IST | `weekday_market_closing` |
| Weekday off-session | `weekday_off_session` |
| Weekend | `weekend` |

Unsupported or missing market phases fail explicitly instead of falling back
to a shared market baseline. Reference generation now uses a 56-calendar-day
window at 15-minute intervals and the supplied trading calendar; only finite,
in-range CPU values from marked trading dates enter market contexts. A context
is ready only when calendar coverage is complete and it has at least 100 valid
observations. An unready context fails closed and is not warmed from live
samples. Reference histories remain bounded to the existing 512-value scoring
window.

The 56-day synthetic reference yielded 111 opening, 666 midday, and 148
closing observations. Midday scoring retains up to 512 of its 666 collected
values. The 2026 project calendar is explicit and supplied by the project; it
is not independently verified against exchange notices. The reference values
are generated synthetic data, not 56 days of observed market telemetry.

The existing median/MAD scoring, threshold multiplier and floor, sustained
residual rule, quarantine, injected-sample exclusion, and 100-observation
readiness threshold were not changed. Per-context detector histories and
readiness are persisted. A new additive `detector_baseline_readiness` table
records readiness, reason, observation count, reference interval, and calendar
source. Legacy shared-context state and existing anomaly decisions/events are
not copied, rewritten, or reclassified.

## Validation results

### Tests and diagnostics

- Complete non-archival test suite: **291 passed**, one dependency
  deprecation warning, in 318.73 seconds.
- Focused detector/generator/storage tests: 59 passed.
- Runtime, injection, simulation, and experimental tests: 41 passed.
- Pylance diagnostics for the touched core implementation and key tests:
  no diagnostics.
- Database-backed tests used disposable temporary databases; no production or
  historical database was modified.

### Detector behavior

The fixed-seed phase-specific evaluation tested 3,000 normal samples and
flagged 281: **9.37% false-positive rate**, above the provisional 5% limit.
Across five seeds, 1,415 of 15,000 normal samples were flagged:
**9.43%**. In the 1,500 normal opening/midday/closing samples in the
fixed-seed report, the respective false-positive counts were 168, 8, and 31.
These controlled synthetic samples are not a production-rate estimate.

Other tested behavior:

- The evaluation reported 6/6 detection for sustained +15 CPU-point incidents
  lasting 20 seconds, with 119/120 anomalous samples flagged and a mean first
  detection delay of 1/6 second.
- For +15 CPU-point, one-sample incidents, incident detection was 2/3 in the
  phase comparison. The detector is not shown to reliably detect every brief
  moderate deviation.
- In the gradual-change test, a 0.5-point-per-second drift was first detected
  after 14 seconds; 46 of 60 samples were flagged and the baseline did not
  shift. Slower slopes were detected later (0.25: 23 seconds; 0.1: 49 seconds).

### Shared-baseline comparison

A deterministic 22,500-sample synthetic normal market day (seed 116002)
produced 9,359 flagged samples with the previous shared context and 8,183 with
phase-specific contexts, a reduction of 1,176 samples (**12.6%**). This was
not a broad reliability trial and the phase-specific result still indicates
substantial false-alert activity.

| Phase | Shared flags | Phase-specific flags |
|---|---:|---:|
| Opening | 1,909 | 1,468 |
| Midday | 3,914 | 4,419 |
| Closing | 3,536 | 2,296 |

Alert episode starts increased from 721 to 974. The reduction in sample flags
therefore did not reduce grouped episode boundaries; context separation itself
also creates phase-specific episode boundaries. Three injected 10-second
CPU=95 incidents were detected immediately by both versions. These are
deterministic synthetic comparisons, not independent holdout validation.

## Changed surfaces

- `telemetry/detector.py`: phase-key mapping, calendar-filtered 56-day
  reference construction, per-context readiness, fail-closed behavior.
- `telemetry/market_calendar_2026.py`: explicit calendar mapping helper.
- `telemetry/storage.py`: additive readiness persistence and calendar loading.
- `telemetry/worker.py`, `telemetry/demo_replay.py`: calendar-aware seeding.
- `telemetry/evaluation.py`, `telemetry/evaluation_phase35c.py`: phase-context
  evaluation and canonical market schedule.
- Related detector, evaluation, injection, simulation, and context tests.
- `README.md`: updated reference period, context, readiness, and evaluation
  documentation.

## Limitations and follow-up

1. The built-in calendar only covers 2026. Runs outside its coverage can remain
   `NOT_READY` unless a complete persisted calendar is supplied.
2. Calendar-filtered reference samples are generated, not observed historical
   exchange telemetry. Calendar sufficiency does not prove baseline
   representativeness.
3. Normal false-positive rate is 9.43% across the five-seed test, exceeding
   the provisional 5% target. The midday flags increased in the one-day
   comparison.
4. No production-scale detection latency, resource, memory, or continuous
   multi-day operational benchmark was collected in this implementation
   validation.
5. Historical state compatibility is conservative: old shared state is
   retained but not migrated into the new phase contexts. Existing decisions
   remain unchanged.

The next step should be a separately designed, locked normal/anomaly holdout
evaluation that investigates false positives by phase before any production
readiness decision. Do not tune against that locked holdout.
