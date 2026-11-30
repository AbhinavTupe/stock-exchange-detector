# Phase 11.17 — Fair Bucket-Level Model Evaluation

## Status and scope

**COMPLETE:** 300 labeled 15-minute buckets, exactly 900 samples each (270,000 samples total), generated into the separate `data/phase11_17_eval.sqlite3`. There are 50 normal and 50 anomalous buckets in each of opening, active/midday, and closing sessions. Data is synthetic and for experimental/demo evaluation only.

The test period spans 2026-11-06 through 2026-12-23. One injected metric per anomalous bucket is labeled anomalous; the other two metric decisions in that bucket are labeled normal. Severity/duration distribution is LOW: 49 (15 sec), MEDIUM: 50 (60 sec), HIGH: 51 (180 sec). The 15/60/180-second events are evaluated only at completed 15-minute bucket level; no minute-level detection is claimed.

The evaluation runner reuses the Phase 11.16 generator/scorer and uses the separate Phase 11.15 clean historical synthetic DB for both models' matched training baselines. No evaluation samples are used for Isolation Forest training; Phase 11.10 scoring and frozen configuration are unchanged. Both models receive the same persisted telemetry bucket and labels.

## Overall bucket × metric results

Evaluation unit: each metric in each completed bucket (900 decisions; 150 anomalous and 750 normal).

| Model | TP | FP | TN | FN | Precision | Recall | F1 | False-positive rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Phase 11.10 Adaptive Detector | 9 | 1 | 749 | 141 | 0.9000 | 0.0600 | 0.1125 | 0.00133 |
| Isolation Forest | 0 | 0 | 750 | 150 | 0.0000 | 0.0000 | 0.0000 | 0.00000 |

Confusion matrices (rows: actual anomaly, actual normal; columns: predicted anomaly, predicted normal):

- Phase 11.10: `[[9, 141], [1, 749]]`
- Isolation Forest: `[[0, 150], [0, 750]]`

Phase 11.10 has higher measured F1 by 0.1125 on this dataset. Its recall is low: it missed 141 of 150 anomalous metric-bucket decisions. Isolation Forest missed all 150. This controlled synthetic evaluation is not evidence of production superiority.

## Session-wise results

Counts are TP/FP/TN/FN, followed by precision/recall/F1.

| Session | Model | TP/FP/TN/FN | Precision | Recall | F1 |
|---|---|---:|---:|---:|---:|
| Opening | Phase 11.10 | 3/0/250/47 | 1.0000 | 0.0600 | 0.1132 |
| Opening | Isolation Forest | 0/0/250/50 | 0 | 0 | 0 |
| Active/midday | Phase 11.10 | 2/1/249/48 | 0.6667 | 0.0400 | 0.0755 |
| Active/midday | Isolation Forest | 0/0/250/50 | 0 | 0 | 0 |
| Closing | Phase 11.10 | 4/0/250/46 | 1.0000 | 0.0800 | 0.1481 |
| Closing | Isolation Forest | 0/0/250/50 | 0 | 0 | 0 |

## Severity-wise results

Each severity subset includes all 750 normal metric decisions as negative controls. Counts are TP/FP/TN/FN.

| Severity | Model | TP/FP/TN/FN | Precision | Recall | F1 |
|---|---|---:|---:|---:|---:|
| Low (15 sec; 49 positives) | Phase 11.10 | 0/1/749/49 | 0 | 0 | 0 |
| Low | Isolation Forest | 0/0/750/49 | 0 | 0 | 0 |
| Medium (60 sec; 50 positives) | Phase 11.10 | 2/1/749/48 | 0.6667 | 0.0400 | 0.0755 |
| Medium | Isolation Forest | 0/0/750/50 | 0 | 0 | 0 |
| High (180 sec; 51 positives) | Phase 11.10 | 7/1/749/44 | 0.8750 | 0.1373 | 0.2373 |
| High | Isolation Forest | 0/0/750/51 | 0 | 0 | 0 |

## Per-bucket record and limitations

[phase11_17_15m_bucket_results.csv](./phase11_17_15m_bucket_results.csv) contains all 300 bucket records: start/end, session, exact sample count, CPU/RAM/TPS actual averages and historical expected baselines, per-metric ground truth and injection details, Phase 11.10 score/threshold/readiness/result, Isolation Forest score/result, and model agreement.

The run completed all 300 buckets. Validation confirmed 900 ground-truth metric labels, 900 persisted model decisions, 300 CSV rows with exactly 900 samples each, matching model inputs/labels, and `PRAGMA quick_check=ok` for both evaluation DB and result sidecar. Metrics were recalculated independently from confusion-matrix counts.

The default pytest discovery has six pre-existing import-file mismatch errors from duplicate test modules in preserved `data/backups` snapshots. The active suite had passed 312 tests under `python -m pytest -q --ignore=data` during Phase 11.16. Phase 11.17 metric and compatibility tests are recorded in [phase11_17_test_results.json](./phase11_17_test_results.json).

Phase 11.16 demo database hashes and frozen config hash matched their pre-evaluation values. Original databases/configuration were not changed. No production validation is claimed.
