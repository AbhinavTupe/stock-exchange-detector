# Phase 11.8 — Shared Dataset and Evaluation Design

## Dataset

The evaluation used the project's `telemetry.generator.generate_sample()` and its 2026 market-calendar implementation. It called the actual official 15-minute pipeline on two independent seeds and disposable SQLite databases. The project calendar is user-provided; this evaluation did not independently verify exchange holidays.

| Partition | Trading days per seed | Dates | Purpose |
|---|---:|---|---|
| Calibration | 14 | 2026-06-10–2026-06-30 (trading dates only) | Establish the detector's historical bucket reference; no holdout labels |
| Normal holdout | 10 | 2026-07-01–2026-07-14 (trading dates only) | Estimate normal-operation flags |
| Incident holdout | 15 | 2026-07-15–2026-08-04 (trading dates only) | Measure labeled incident detection |

Each trading day contains 25 15-minute market buckets and 22,500 one-second samples. Across two seeds this produced 1,755,000 samples: 630,000 calibration samples, 450,000 normal-control samples, and 675,000 incident-holdout samples. Calibration, normal, and incident phases used independent random streams per seed. Dates are serialized in `phase11_8_validation.json`.

## Coverage and ground truth

The incident set has **612 distinct incidents** (306 per seed): CPU, RAM, and TPS; opening, active-trading, and closing; HIGH and LOW; mild, moderate, and extreme; and 1-, 3-, 5-, 15-, 30-, and 60-minute durations. Each metric has 204 incidents. Opening-session 60-minute incidents were omitted because a 60-minute event cannot remain within the 45-minute opening session. Other phase/duration combinations were included.

CPU and RAM perturbations were ±6, ±15, or ±30 percentage points. TPS perturbations were ±20%, ±40%, or ±70% of the generated TPS, bounded to non-negative integer TPS. Perturbations were applied to generated samples for their specified duration. The incident label was stored only in the evaluation schedule; no scenario label or `anomaly_injected` marker was written into telemetry context. The detector received only timestamps and metric values.

The holdout contains 20 seed-days of normal controls and 30 seed-days with incidents. This is a useful controlled test set, but the control period is short for estimating rare false alerts; zero observed false alerts is not evidence that the production false-positive rate is zero.

## Detector execution and evaluation units

For each seed, 14 calibration days were processed through `process_completed_bucket_windows()`. Ten normal holdout days were then processed chronologically and summarized before their temporary telemetry/bucket summaries were removed from the reference database; fifteen incident days were processed chronologically in the same way. Detector decisions remain persisted in each disposable DB until its integrity audit. This kept ground-truth labels out of the pipeline and prevented normal holdout data from becoming calibration data for later incident dates.

The official CPU decision and independent CPU/RAM/TPS metric decisions were collected separately. `BASELINE_READY` was required for sample-window confusion matrices. Incident recall matched every incident to all overlapping decisions for that metric and counted an incident once, even if several affected buckets were flagged. A wrong-direction flag would count as an alert but not a direction-correct detection.

## Data-quality validation

- Expected holdout buckets: 500 normal-control and 750 incident-holdout buckets across both seeds.
- Complete buckets: 500/500 and 750/750, respectively.
- Minimum and maximum observed coverage: 100% for both partitions.
- Aggregator-marked injected samples and contaminated buckets: zero.
- Clean-control metric decisions: 1,500; all 1,500 were baseline-ready.
- Disposable SQLite integrity checks: `ok` for both seeds.
- Ground-truth label leakage rows in disposable telemetry: zero.
- `/api/telemetry/15m` integration check: HTTP 200; 25 returned bucket decisions; all had three metric decisions.

## Reproducibility

The validation JSON records seeds `11501` and `11502`, date partitions, scoring defaults and environment overrides, every incident and overlapping decision, raw confusion counts, Wilson intervals, database hashes, API check, and run measurements. Both disposable database files were removed after integrity and label-leak checks. Protected workspace database hashes were identical before and after the evaluation.

The official rule defaults were not tuned: CPU and RAM thresholds 6.0 and floors 1.0; TPS threshold 5.0 and floor 150; readiness at seven comparable buckets. No source, configuration, test, historical data, or production database was changed.

## Limitations

The synthetic generator and project calendar are not independent ground truth for real exchange behavior. The two seeds share generator structure and are not equivalent to independent production populations. Wilson intervals are nominal binomial intervals and do not account for temporal, per-day, or per-seed clustering. The official pipeline persists bucket decisions rather than a dedicated 15-minute alert-event table; event counts in the evaluation are derived. CPU/RAM/TPS perturbations are explicit test conditions, not claims about observed exchange incident magnitudes.
