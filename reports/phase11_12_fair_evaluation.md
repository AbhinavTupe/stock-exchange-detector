# Phase 11.12 - Fair Evaluation of Phase 11.10 Against the Official Detector

## Status: BLOCKED - original raw holdout unavailable

**A valid head-to-head run was not performed.** The exact Phase 11.8 evaluation raw samples and disposable databases have been removed. The user instruction prohibits generating replacement synthetic data, so Phase 11.10 cannot be run against the same raw split without violating scope. No Phase 11.10 metric below is inferred or copied from its separate holdout.

## Primary official dataset and split

The primary dataset is the Phase 11.8 official 15-minute reliability evaluation, not the demo database or the earlier Phase 11.5I ten-incident comparison. Its source records are [phase11_8_validation.json](./phase11_8_validation.json), [phase11_8_dataset_summary.md](./phase11_8_dataset_summary.md), and [phase11_8_reliability_evaluation.md](./phase11_8_reliability_evaluation.md).

- Seeds: [11501, 11502]; 1,755,000 one-second samples in total (630,000 calibration, 450,000 normal control, 675,000 incident holdout).
- Calibration: 14 trading days per seed, 2026-06-10 through 2026-06-30.
- Normal control: 10 trading days per seed, 2026-07-01 through 2026-07-14; 500 expected complete 15-minute buckets and 1,500 metric decisions.
- Incident holdout: 15 trading days per seed, 2026-07-15 through 2026-08-04; 750 expected complete buckets and 612 labeled incidents.
- Each bucket has 900 one-second samples. Original audit reports 100% coverage, no contaminated/injected-marked holdout buckets, and zero label rows in detector input.
- Incident labels cover CPU/RAM/TPS, HIGH/LOW, opening/active-trading/closing, mild/moderate/extreme and 1/3/5/15/30/60 minutes. Extreme is mapped to the reporting term severe; source label remains in CSV.

### Raw-data availability

No raw artifact for these dates/seeds is present in `data/`. The official report says both disposable SQLite evaluation databases were removed and records `all_evaluation_databases_removed=true`; their recorded temp paths do not exist now. The remaining JSON contains per-incident labels and persisted decisions/bucket summaries, not the 900-value raw metric series required by Phase 11.10. The available `reference_v1`-`reference_v6` CSVs are one-minute clean unlabelled datasets with different seeds/date ranges; demo and historical databases are not the locked split. They were not substituted.

The Phase 11.10 evaluator would generate new bucket data and remap scenarios to new seeds/date partitions. That does not satisfy this identical-data task and was not run. The Phase 11.10 selected configuration was inspected but not retuned.

## Results preserved from the original official report

**These are reported original results, not a new rerun against raw samples.**

| Unit | TP | FP | FN | TN | Recall | Precision | FPR | False-alert episodes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Incident-level combined metric detector | 246 | Not defined* | 366 | Not defined* | 40.2% | 100.0% (persisted unique-event precision) | Not applicable | 0 |
| 15-minute metric-decision windows, combined | 488 | 0 | 387 | 1500 | 55.8% | 100.0% | 0.0% | 0 |
| Phase 11.10 on this split | Not run | Not run | Not run | Not run | NOT CALCULABLE | NOT CALCULABLE | NOT CALCULABLE | NOT CALCULABLE |

* Incident-level dataset consists of labeled incidents; FP/TN are not defined at this unit. Normal-control false alerts are measured separately. The persisted official metric uses unique false-alert event evidence. Sample-window unit is one 15-minute metric decision, not a raw second.

### Official incident recall strata (persisted outcomes)

| Dimension | Group | Detected / incidents | Recall |
|---|---|---:|---:|
| Severity (source magnitude) | mild (mild) | 61 / 204 | 29.9% |
| Severity (source magnitude) | moderate (moderate) | 91 / 204 | 44.6% |
| Severity (source magnitude) | severe (extreme) | 94 / 204 | 46.1% |
| Duration | 1-minute | 0 / 108 | 0.0% |
| Duration | 15-minute | 83 / 108 | 76.9% |
| Duration | 3-minute | 0 / 108 | 0.0% |
| Duration | 30-minute | 95 / 108 | 88.0% |
| Duration | 5-minute | 1 / 108 | 0.9% |
| Duration | 60-minute | 67 / 72 | 93.1% |
| Session | active_trading | 91 / 216 | 42.1% |
| Session | closing | 90 / 216 | 41.7% |
| Session | opening | 65 / 180 | 36.1% |

Official detection-delay distribution for detected incidents only (n=246): median 15 min, mean 16.34 min, nearest-rank p25/p75/p90 15/15/15 min, range 15-60 min.

Original normal controls have 0/1,500 false-positive metric decisions and 0 derived false-alert episodes. Session-transition false positives are also zero as a subset of those zero control alerts. Candidate false-positive rate, transition flags, delay distribution, sample-level precision, and recall strata are all **not calculable**.

## Phase 11.10 fair comparison

No identical-sample comparison was possible. The official JSON supports auditing its recorded results and labels, but does not contain raw bucket series for running the experimental scan. Applying the candidate to aggregate medians or using another generated split would change the input and violate the instructions. Thus the comparison CSV preserves all 612 official case outcomes and labels while explicitly leaving candidate detection fields blank / `NOT_RUN_RAW_UNAVAILABLE`.

No new synthetic data was generated. Neither detector source, configuration, nor database was modified. A valid rerun requires the original Phase 11.8 raw sample stream (including calibration and normal controls) or an approved archived copy; without it, Phase 11.12 remains blocked.

## Artifacts

- [Machine-readable evaluation status and persisted official metrics](./phase11_12_fair_evaluation.json)
- [Per-incident aligned audit CSV (candidate not run)](./phase11_12_detector_comparison.csv)
- Source evidence checksum (SHA-256): `328082970873cbec17e08230947e6a8fd9777572ce8a474e6b2c81b8c88b6079`.
