# Phase 11.4 detection logic

Historical telemetry teaches the detector what normal exchange activity looks
like. Live telemetry represents current activity. Samples are aggregated into
completed 15-minute buckets.

For each metric independently, the detector selects recent eligible buckets from
the same market session and exact time slot. The median is the normal level and
the median absolute deviation (MAD) measures normal variability. The scale is
`max(1.4826 * MAD, metric floor)`. CPU, RAM, and TPS have separate baselines,
scores, thresholds, readiness, and decisions.

The HIGH score is `(target median - baseline median) / scale`; the LOW score is
`(baseline median - target median) / scale`. Crossing the frozen threshold
produces `HIGH_ANOMALY` or `LOW_ANOMALY`. Otherwise the result is `NORMAL`.
Insufficient history is reported as `INSUFFICIENT_DATA` or `WARMING_UP`, not as a
false normal result.

This is an adaptive statistical median/MAD baseline detector, not a trained ML
model. Eligible historical data updates future baselines, while the scoring
configuration remains frozen: CPU 6.0/1.0, RAM 6.0/1.0, and TPS 5.0/150.
