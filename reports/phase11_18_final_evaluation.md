# Phase 11.18 Experimental Detector - Final Evaluation

**Overall status: INCOMPLETE (acceptance not demonstrated).** The evaluation completed, but Phase 11.18 did not improve recall over the frozen Phase 11.10 detector at the comparable completed-15-minute-bucket x metric level.

## Diagnosis: Phase 11.17 misses

Phase 11.10 detected 9 of 150 anomalous metric decisions (6% recall) and missed 141. Misses spanned severity (LOW 49, MEDIUM 48, HIGH 44), metric (CPU 46, RAM 50, TPS 45), and session (opening 47, active 48, closing 46). In this dataset, severity/duration pairs were LOW/15 seconds, MEDIUM/60 seconds, and HIGH/180 seconds, so the 141 misses comprised 49, 48, and 44 cases at those respective durations. Persisted explanations show 70 misses below the frozen score threshold; 71 cleared the threshold but failed the existing persistence gate. For example, an active-session HIGH CPU case scored 23.3649 against an 8.0105 threshold, yet its longest abnormal run was only 4 seconds against a 5-second persistence requirement. Other explanations show 1-3 abnormal seconds against 4-5 seconds required. The failure was split between sub-threshold scores and brief bursts rejected by persistence, not a single metric/session issue.

## Implementation

Added a separate Phase 11.18 scorer; Phase 11.10 scoring/configuration and Isolation Forest implementation were not edited. Phase 11.18 uses 60-second rolling windows at 15-second steps, session/slot-specific references from seven clean historical buckets, robust median/MAD scoring, a fixed robust-z threshold of 4.0, and a 10-second persistence gate. CPU, RAM, and TPS are scored independently.

## Holdout and fairness

Unseen deterministic synthetic holdout (seed 111018): 72 complete 15-minute buckets x 900 samples = 64800 samples; 24 buckets in each of opening, active/midday, and closing; 12 normal and 12 anomalous per session. The anomalous cases span 1/3/5/15 minutes and LOW/MEDIUM/HIGH severity, including six multi-metric cases. Training/reference data comes from separate clean Phase 11.15 history; the holdout was not used for training or threshold tuning. Phase 11.10 and Isolation Forest receive the same persisted bucket telemetry; Phase 11.18 derives one-minute windows from those exact samples.

The primary comparison is the same 216 bucket x metric decisions for the three bucket-level results. Phase 11.18 rolling-minute results use a separate unit: 12,312 overlapping 60-second window x metric decisions, labeled positive at >=30 seconds of ground-truth overlap. Do not compare these minute metrics as if they were bucket-level metrics.

## 15-minute bucket x metric results

| Model | TP | FP | TN | FN | Precision | Recall | F1 | FPR |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| phase_11_10 | 42 | 1 | 173 | 0 | 0.9767 | 1.0000 | 0.9882 | 0.0057 |
| isolation_forest | 19 | 29 | 145 | 23 | 0.3958 | 0.4524 | 0.4222 | 0.1667 |
| phase_11_18_bucket_any_1m_alarm | 42 | 0 | 174 | 0 | 1.0000 | 1.0000 | 1.0000 | 0.0000 |

Confusion matrix convention: rows are actual [ANOMALY, NORMAL], columns are predicted [ANOMALY, NORMAL].

- **phase_11_10:** [[42, 0], [1, 173]]
- **isolation_forest:** [[19, 23], [29, 145]]
- **phase_11_18_bucket_any_1m_alarm:** [[42, 0], [0, 174]]

## Phase 11.18 one-minute rolling-window results (separate unit)

TP 942, FP 51, TN 11319, FN 0; precision 0.9486, recall 1.0000, F1 0.9736, FPR 0.0045. Confusion matrix (actual rows, predicted columns): [[942, 0], [51, 11319]].

Mean detection delay for the 42 anomalous metric events detected by Phase 11.18 was 28.2 seconds (median 15 seconds, range 15-60). The completed-bucket detectors report at bucket close; their mean delay was 732.9 seconds for Phase 11.10 and 786.3 seconds for Isolation Forest. These delay values use different detector decision times and are descriptive only.

## Grouped results

Recall by session at the comparable bucket x metric level:
- opening: Phase 11.10 1.000; Isolation Forest 0.500; Phase 11.18 1.000.
- active_trading: Phase 11.10 1.000; Isolation Forest 0.429; Phase 11.18 1.000.
- closing: Phase 11.10 1.000; Isolation Forest 0.429; Phase 11.18 1.000.

Severity- and duration-wise confusion metrics are in the comparison JSON. These strata include all normal decisions as negatives. Full per-bucket actual averages, clean-baseline expected values, ground-truth severity/duration/injection times, model scores/status/readiness, and agreement fields are in [phase11_18_bucket_results.csv](./phase11_18_bucket_results.csv); all rolling-minute decisions are in [phase11_18_minute_results.csv](./phase11_18_minute_results.csv).

## Independent validation and protection

- Metric formulas were independently recomputed from TP/FP/TN/FN; all reported summary, session, metric, severity, duration, and minute strata matched.
- SQLite `PRAGMA quick_check`: `ok`; holdout DB contains 72 buckets and 64,800 telemetry samples.
- Focused tests: 2 passed; Python compilation passed.
- SHA-256 checks matched persisted Phase 11.15/11.16 records for the frozen configuration and three protected Phase 11.16 databases. No frozen detector, selected config, Isolation Forest source, Phase 11.16 demo database, or dashboard file was edited in this task.

## Decision and limitations

**INCOMPLETE.** The 15-minute bucket x metric recall of Phase 11.18 is 1.000, tied with Phase 11.10; therefore the required strict improvement was not demonstrated. The minute-level result shows earlier detection on this synthetic fixture, but it does not establish superior bucket-level recall, production suitability, or performance on real market telemetry. False positives are per overlapping windows and have not been deduplicated into incident-level alerts. Holdout size (72 buckets) is smaller than the earlier 300-bucket target.

Final comparison JSON: [phase11_18_model_comparison.json](./phase11_18_model_comparison.json). Test results: [phase11_18_test_results.json](./phase11_18_test_results.json).
