# Phase 11.8 — Official 15-Minute Detector Reliability Evaluation

## Verdict: FAIL

The controlled synthetic holdout detected **246 of 612 incidents (40.2%; 95% Wilson CI 36.4%–44.1%)**. This does not meet the 98% recall goal. It does not establish production generalization, but it does not support accepting the current detector as meeting that reliability target.

No detector, threshold, configuration, test, or existing database was changed. Full per-incident and per-overlapping-window evidence is in [phase11_8_validation.json](./phase11_8_validation.json); dataset construction is in [phase11_8_dataset_summary.md](./phase11_8_dataset_summary.md).

## Scope and method

The evaluation called the authoritative `process_completed_bucket_windows()` pipeline, which aggregates completed 15-minute buckets, builds same-session/same-slot baselines, scores the CPU-only official decision and the independent CPU/RAM/TPS metric decisions, and persists the results. It did not substitute the legacy `evaluation_15m.py` harness, one-second CPU diagnostic, or five-minute early-warning decisions for official outcomes. The `/api/telemetry/15m` response was also checked against a disposable database.

For incident-level recall, an incident counted as detected if at least one overlapping metric decision flagged; direction correctness was checked separately. For sample-level metrics, one observation means one 15-minute metric decision window, not a raw one-second sample. Detection delay ends at the first correct flagged bucket's completion. False-alert episodes group consecutive same-metric, same-session, same-direction flags on clean normal-control dates. The official pipeline has no separate persisted alert-event table.

## Primary metric-bucket results

| Metric | Incidents detected / total | Incident recall (95% Wilson CI) | Missed | Median delay | Normal-control flags |
|---|---:|---:|---:|---:|---:|
| CPU | 83 / 204 | 40.7% (34.2%–47.5%) | 121 | 15 min | 0 / 500 |
| RAM | 82 / 204 | 40.2% (33.7%–47.0%) | 122 | 15 min | 0 / 500 |
| TPS | 81 / 204 | 39.7% (33.2%–46.6%) | 123 | 15 min | 0 / 500 |
| **Combined** | **246 / 612** | **40.2% (36.4%–44.1%)** | **366** | **15 min** | **0 / 1,500** |

All detected incidents had the expected direction. The three-metric detector produced **0 false-alert episodes** across 20 normal-control seed-days (two seeds × ten days); grouping is derived from persisted decisions, not a stored event count. Sample-window false-positive rate was 0/1,500, with a 95% Wilson interval of 0%–0.255%. Event-rate uncertainty remains wide with this limited number of control days. Precision was 100% in this holdout only and must not be interpreted as a production estimate.

The separate CPU-only official decision produced 84/204 incident detections (41.2%; 95% Wilson CI 34.6%–48.0%), 165/312 positive CPU windows detected, and 0/500 normal-control flags. It is reported separately from the CPU entry in the three-metric results.

### Sample-window confusion matrices

| Metric path | TP | FP | TN | FN | Recall | Precision | F1 | FPR (95% Wilson CI) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| CPU metric decision | 169 | 0 | 500 | 127 | 57.1% | 100% | 0.727 | 0% (0%–0.762%) |
| RAM metric decision | 161 | 0 | 500 | 125 | 56.3% | 100% | 0.720 | 0% (0%–0.762%) |
| TPS metric decision | 158 | 0 | 500 | 135 | 53.9% | 100% | 0.701 | 0% (0%–0.762%) |
| Combined metric decisions | 488 | 0 | 1,500 | 387 | 55.8% | 100% | 0.716 | 0% (0%–0.255%) |
| CPU-only official decision | 165 | 0 | 500 | 147 | 52.9% | 100% | 0.692 | 0% (0%–0.762%) |

The combined sample-window confusion matrix counts each metric decision separately; it is not the incident-level matrix. Wilson intervals treat windows/incidents as binomial observations and do not adjust for clustering by date, seed, or incident.

## Findings by scenario

| Dimension | Detected / total | Recall |
|---|---:|---:|
| Opening | 65 / 180 | 36.1% |
| Active trading | 91 / 216 | 42.1% |
| Closing | 90 / 216 | 41.7% |
| 1 minute | 0 / 108 | 0% |
| 3 minutes | 0 / 108 | 0% |
| 5 minutes | 1 / 108 | 0.9% |
| 15 minutes | 83 / 108 | 76.9% |
| 30 minutes | 95 / 108 | 88.0% |
| 60 minutes | 67 / 72 | 93.1% |
| Mild | 61 / 204 | 29.9% |
| Moderate | 91 / 204 | 44.6% |
| Extreme | 94 / 204 | 46.1% |
| HIGH | 122 / 306 | 39.9% |
| LOW | 124 / 306 | 40.5% |

Opening 60-minute incidents were excluded because they cannot fit wholly within the 09:15–10:00 opening session. The per-metric × session × duration × magnitude × direction breakdown and all 612 incident cases are in the validation JSON.

## Miss and duplicate-decision analysis

- **366 incidents were missed.** All 216 one- and three-minute incidents were missed; 107/108 five-minute incidents were missed. This is consistent with the official detector using a 15-minute bucket median: short changes occupy too little of the bucket to reliably move its median.
- **320 misses had ready baselines for every affected window**, but every affected decision remained NORMAL. The frozen score did not meet its threshold; this is a sensitivity/aggregation limitation, not a direction error.
- **45 additional misses had WARMING_UP for every affected window**, and one had a mix of ready and warming windows. Baseline readiness therefore explains a subset, not the majority. The 1,500 clean normal metric-control decisions were all baseline-ready.
- No detected incident was flagged in the wrong direction.
- No false-alert episodes occurred in normal controls. On incident-positive windows, 138 of 246 detected incidents had more than one flagged 15-minute decision: **242 additional flagged windows after the first** (49.6% of 488 flagged positive windows). These are repeated decisions, not independently persisted alert events.

## Configuration and operational checks

Scoring environment overrides were unset. The frozen defaults were CPU/RAM threshold 6.0 with scale floor 1.0, TPS threshold 5.0 with floor 150 TPS, and seven comparable buckets for baseline readiness. Two independent random seeds used 14 calibration trading days each, ten normal holdout days each, and fifteen incident holdout days each. Holdout labels were not placed in detector input or telemetry context.

The evaluation generated 1,755,000 one-second samples. All 1,250 holdout buckets were complete with 100% coverage; no injected samples or contaminated buckets were marked by the aggregator. The 15-minute API returned 25 decisions for the checked trading date, each with CPU, RAM, and TPS metric decisions.

Evaluation wall time was 737.6 seconds (process CPU 658.1 seconds); ten five-trading-day holdout scheduler batches had median processing time 22.67 seconds and maximum 23.44 seconds. That is approximately 0.201 ms per input telemetry sample at the median batch time, including SQLite scans/writes; it is not isolated scoring-kernel latency. Whole-harness process CPU time was 0.375 ms per generated sample, including telemetry generation and evaluation. Peak Python-tracked allocations were 20.1 MB; SQLite native memory was not measured. Online response latency beyond bucket completion was not independently measured.

Focused regression validation passed: **36 tests passed** across the official bucket analysis, scoring, and 15-minute API tests; one existing Starlette/httpx deprecation warning was emitted.

## Limitations

This is a deterministic synthetic evaluation using the project-provided 2026 market calendar, not an external exchange-calendar audit or production telemetry study. The confidence intervals do not account for clustered outcomes. No long-term/real-market distribution shift, early-warning lead time, or production alert-delivery latency was tested. The observed 40.2% incident recall is specific to the stated magnitudes, durations, generator, holdout dates, and frozen configuration.

## Recommendation

Do not claim 98% recall or production readiness. Preserve the current official detector behavior pending company approval. The evidence supports a follow-up design/evaluation of a distinct short-window signal and a targeted investigation of the 46 incidents with at least one non-ready affected bucket. Any change to frozen aggregation, scoring, thresholds, scale floors, readiness, baseline eligibility, or official alert semantics requires explicit company approval and a new locked, independent evaluation.
