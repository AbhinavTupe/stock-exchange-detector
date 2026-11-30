# Phase 11.2 — Detection Delay Audit

## Finding

The Phase 11.1 value of **900 seconds is not a measured mean event-to-detection
delay**. It is inserted as a constant for every true positive in
`telemetry/evaluation_bucket_scoring.py` (`_metric_confusion` and
`_metric_direction_confusion`, `delays.append(TARGET_SECONDS)`). The evaluator's
`TARGET_SECONDS` is 900. Its multi-metric records contain a scenario duration,
but no anomaly-start timestamp, bucket timestamps, decision timestamp, or
persistence timestamp. Therefore the reported 900 seconds is the configured
bucket length, not an elapsed time calculated from timestamps.

## Timestamp audit

| Timestamp | Evaluator | Official pipeline |
|---|---|---|
| Anomaly/event start | Not recorded in multi-metric records; only a scenario duration and bucket-level effect are retained. The controlled timestamp test supplies explicit onsets. | Not recorded by the official decision row. |
| Bucket start/end | Not recorded in multi-metric evaluator records. | Persisted on the aggregate and decision; bucket intervals are half-open and 900 seconds. |
| Decision time | Not recorded; the evaluator appends the constant `TARGET_SECONDS`. | Scoring is performed only after the bucket end is no later than the scheduler's `safe_now`. No separate decision-clock field is stored. |
| Persistence time | Not recorded. | `decided_at_utc` is written using `datetime.now(timezone.utc)` in `persist_metric_official_decision`. This is a persistence timestamp, not an event-onset timestamp. |

For a real-time run with synchronized clocks, `bucket_end_utc` is the earliest
official decision time. `decided_at_utc - bucket_end_utc` can measure post-end
processing/persistence delay for a particular decision. Event-to-detection
elapsed time additionally requires the event's start timestamp:

`decision time - event start = (bucket end - event start) + (decision time - bucket end)`

The evaluator does not provide either endpoint. In accelerated simulation,
`decided_at_utc` uses wall-clock time while bucket timestamps use simulated
time; subtracting them is not a valid processing-delay measurement. For
example, the isolated 60x screenshot run persisted decisions at about
08:15 UTC for buckets ending 04:00–04:30 UTC. That difference is a clock-domain
artifact, not a four-hour worker delay.

## Controlled timestamp experiment

The existing scorer was exercised on 900 one-second values for a CPU bucket
starting **2026-11-04 09:15 IST** and ending **09:30 IST**. The baseline was
seven constant values of 50; the event value was 90. For each detected case,
the logical decision timestamp is the completed bucket end. Times below are
computed by subtracting the event-start timestamp from that decision timestamp.

| Event onset offset | Event active within bucket | Bucket median | Decision | Event-to-bucket-decision elapsed |
|---:|---:|---:|---|---:|
| 0 s | 900 s | 90 | HIGH_ANOMALY | 900 s |
| 225 s | 675 s | 90 | HIGH_ANOMALY | 675 s |
| 450 s | 450 s | 70 | HIGH_ANOMALY | 450 s |
| 899 s | 1 s | 50 | NORMAL | No detection; delay undefined |

The three detected controlled cases average **675 seconds**, but this is only
the mean of these deliberately selected test offsets. It is not a system-wide
or production delay estimate. The last case confirms that a large late event
can leave the bucket median unchanged.

## Before and after the audit

- **Before:** all true positives were assigned 900 seconds, independent of
  event onset or actual timestamps. The Phase 11.1 figures remain preserved,
  but must be read as the 15-minute bucket interval, not empirical delay.
- **After:** this audit uses `bucket_end - event_start` for the controlled
  timestamped sample sequences and separately identifies the
  `decided_at_utc - bucket_end` processing component. No event-onset or
  synchronized live processing dataset exists in the current evaluator, so no
  corrected holdout-wide mean delay is reported.

No evaluator or detector code was changed. The 900-second field is documented
as a measurement defect/limitation rather than silently rewritten.
