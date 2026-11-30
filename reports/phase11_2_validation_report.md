# Phase 11.2 — Detection Delay, Labels, and Configuration Freeze

**Date:** 2026-11-04  
**Scope:** audit and validation only. No detector, scoring, threshold,
scale-floor, baseline, or aggregation changes were made.

## Summary

The Phase 11.1 mean detection delay of 900 seconds was a constant derived from
the bucket interval, not a timestamp-measured mean. The current evaluator lacks
event-start, bucket, decision, and persistence timestamps. Controlled
timestamped scorer cases measured 900, 675, and 450 seconds from onset to
completed-bucket decision for detected events at offsets 0, 225, and 450
seconds; an event at 899 seconds was not detected because it did not move the
bucket median. These controlled values are not a production latency estimate.

Duration-aware holdout analysis retained all cases. Across the six
metric-direction classifications, 750 positive cases lasted less than 15
minutes (375 TP, 375 FN); 3,000 lasted at least 15 minutes (2,254 TP, 746 FN).
No holdout scenario exceeds 900 seconds, and the evaluator lacks onset/end
timestamps needed to assess actual multi-bucket spans. The short-event results
and the 746 mild-shift misses are documented, not removed.

## Delay and timestamp findings

- `_metric_confusion` and `_metric_direction_confusion` append the constant
  `TARGET_SECONDS` (900) for each true positive. That explains why all six
  prior directional means equal exactly 900 seconds.
- The multi-metric evaluator does not record event onset or target bucket
  timestamps, so the existing aggregate delay cannot be reproduced from event
  timestamps.
- The worker evaluates only when `bucket_end <= safe_now`. Persistence stores
  `decided_at_utc` from host wall-clock `datetime.now`; in accelerated
  simulation this differs from the simulated bucket time.
- Controlled onset timing and the before/after measurement methodology are
  detailed in [phase11_2_detection_delay_audit.md](./phase11_2_detection_delay_audit.md).

## Duration-aware holdout breakdown

Counts are summed across the six metric-direction classifiers. A case is a
metric-direction event case, not a unique market incident. `FP/TN` are reported
in the JSON as the full non-positive reference cohort for each direction; they
are repeated across duration strata and must not be summed across strata.

| Duration cohort | Positive event cases | TP | FN | FP/TN |
|---|---:|---:|---:|---|
| Sub-15-minute events | 750 | 375 | 375 | Reference cohort, per metric-direction in JSON |
| At least 15 minutes | 3,000 | 2,254 | 746 | Reference cohort, per metric-direction in JSON |
| Spanning multiple completed buckets | 0 | N/A | N/A | Not represented in holdout |

The sub-15-minute group consists of 375 30-second events (all leave the
generated bucket median unchanged and are missed) and 375 600-second events
(all counted as detected in this evaluator). The latter are modeled by adding
the full anomaly effect to the target median whenever duration exceeds half a
bucket; they are not generated from a mixed sample series. Thus this split is
duration-aware but the 600-second result is an abstraction, not a faithful
measured median simulation.

The at-least-15-minute cohort contains the 746 mild-shift false negatives.
Those are full-bucket events whose directional scores stay below the current
thresholds. No threshold adjustment was made.

## Mild-shift false-negative audit

All 746 cases were retained with metric, direction, magnitude, event duration,
market session, 15-minute slot, historical median/MAD, scaled MAD, scale,
target median, directional score, configured threshold, and actual/expected
decision in [phase11_2_mild_shift_fn_analysis.json](./phase11_2_mild_shift_fn_analysis.json).

- CPU ±5 percentage points, RAM ±4 percentage points, and TPS ±420.
- Every event lasts 900 seconds and changes the evaluator's target median.
- All 746 scores are below threshold. 720 scales are floor-limited; 26 are
  MAD-limited, where baseline variability increases the scale.
- False-negative counts by session: opening 89/90 (98.89%), active trading
  538/540 (99.63%), closing 119/120 (99.17%). The raw counts reflect different
  numbers of slots per session; the modeled rates do not indicate a distinct
  session-specific cause.

## Individual HIGH dashboard evidence

The actual 60x worker generated target telemetry in a dedicated isolated
simulation database. Its scheduler completed buckets, performed baseline
lookup/scoring, persisted independent decisions, and the dashboard loaded the
API response for that database. The selected rows had 7 valid baselines and
100% target coverage.

| Metric | Slot (IST) | Displayed target end (IST) | Persisted status | Target median / baseline | Score / threshold | Dashboard |
|---|---|---|---|---:|---:|---|
| CPU | 09:15 | 09:30 | HIGH_ANOMALY | 93.27 / 65.49 | 27.78 / 6.0 | [CPU HIGH screenshot](./phase11_2_cpu_high.png) |
| RAM | 09:30 | 09:45 | HIGH_ANOMALY | 89.92 / 62.05 | 27.875 / 6.0 | [RAM HIGH screenshot](./phase11_2_ram_high.png) |
| TPS | 09:45 | 10:00 | HIGH_ANOMALY | 6,668 / 3,666 | 20.017 / 5.0 | [TPS HIGH screenshot](./phase11_2_tps_high.png) |

Each screenshot's metric status, direction, and target-end timestamp agree with
the persisted metric decision's metric/status and bucket end. The dashboard
shows the target bucket end; it does not display the separate
`decided_at_utc` persistence timestamp. The API response and database rows were
compared for the same three target slots. In each single-metric scenario, the
other two metrics remained `NORMAL`.

The fixture database was isolated at `%TEMP%\\phase11_2_high`; no live or
historical database was written. It passed SQLite integrity check. The
accelerated run's wall-clock persistence timestamps are not used as event
delay evidence because the target buckets use simulated timestamps. The
temporary database was removed after the API/SQLite evidence and screenshots
were captured.

## Configuration freeze

The current algorithm, independent CPU/RAM/TPS baselines, high/low decisions,
thresholds, scale floors, readiness requirements, lookback, and eligibility
rules are recorded in
[phase11_2_configuration_freeze.md](./phase11_2_configuration_freeze.md).
They remain unchanged.

## Tests

- Focused Phase 11.2 audit and existing detector/API/storage/evaluator tests:
  **55 passed**, 1 existing Starlette/httpx deprecation warning.
- Full suite: `python -m pytest -q --ignore=data\backups` — **252 passed**,
  1 existing Starlette/httpx deprecation warning.
- Isolated simulation database: SQLite `PRAGMA integrity_check` returned `ok`.
- The existing live, historical, and Phase 11.1 simulation database file
  timestamps were unchanged after the isolated worker/API run.
- Full API payload, persisted decision comparison, and dashboard screenshot
  mapping are captured in
  [phase11_2_duration_aware_evaluation.json](./phase11_2_duration_aware_evaluation.json).

## Remaining limitations and recommendation

- No timestamped real-world event dataset exists to measure overall
  event-to-decision or processing delay.
- Current holdout scenario timestamps and onset positions are not recorded;
  no multi-bucket event cohort is modeled.
- The 30-second labels do not match the detector's 15-minute-median target.
- The 600-second generator shortcut may overstate median changes.
- Mild-shift false negatives remain below threshold; synthetic results do not
  justify weakening thresholds.
- Holdout scenario separation is not independent production validation.
- Historical metric-decision rows are not backfilled by migration.

**Recommendation:** freeze the existing detector configuration as documented,
correct future evaluation labels and timestamp capture before citing delay or
duration-specific accuracy, and validate on representative telemetry before
considering any detector change. This phase did not begin Elasticsearch or
Kibana work.
