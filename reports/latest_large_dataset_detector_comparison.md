# Large Synthetic Dataset Detector Comparison

**Purpose:** Experimental comparison of the frozen Phase 11.18, Phase 11.10, and Phase 11.17 Isolation Forest detectors.  
**Data type:** Synthetic telemetry; simulated market clock; experimental/demo use only.  
**Primary result:** On the held-out test split and the common bucket-by-metric evaluation, Phase 11.10 had the highest measured F1 (0.1212). Its recall was only 0.0667, so this is a narrow result on this generated dataset—not evidence of general detector superiority.

## Dataset generation and resources

The existing deterministic Phase 11.17 generator was run with seed `111017` to create 300 complete 15-minute buckets (900 one-second samples each) in a new database. The source reference was `data/phase11_15_history.sqlite3`; Phase 11.17 records that Isolation Forest used seven clean matched reference buckets and did not train on the generated evaluation database. The Phase 11.10 frozen evaluation configuration was left unchanged. Phase 11.18 used its existing rolling-window evaluator with threshold `4.0`; its output was reduced to one result per metric per bucket for the common comparison.

Before generation, the estimated storage requirement was approximately 124 MB; more than 10 GB was available. The primary SQLite file is 182,038,528 bytes (about 173.6 MiB); all five generated database/export files total 183,061,355 bytes (about 174.7 MiB). The estimate was low, but generation completed without a storage issue. The dataset database passed `PRAGMA integrity_check`.

| Property | Result |
|---|---:|
| Telemetry samples | 270,000 |
| Time span | 2026-11-06 03:45:00Z to 2026-12-23 03:59:59Z |
| Simulated trading dates | 34 |
| Complete 15-minute buckets | 300 |
| Samples per bucket | 900 |
| Buckets by session | 100 opening, 100 active trading/midday, 100 closing |
| Normal samples | 257,085 (95.22%) |
| Labelled anomalous samples | 12,915 (4.78%) |
| Unique anomaly incidents | 150 |
| Evaluation labels | 150 anomalous and 750 normal bucket-by-metric decisions |

Within each session, 50 buckets were normal and 50 had a single-metric injected incident. The generated telemetry has CPU in 30.74–98.54%, RAM in 38.81–82.86%, and TPS in 261–8,592. All ranges and labels are synthetic and are not calibrated against independent real exchange telemetry.

### Labelled scenarios

Incidents vary by metric, direction, severity and duration: low 15-second spikes, medium 60-second sustained steps, and high 180-second sustained steps. Counts below cover the complete dataset; the sample count is the number of labelled anomalous seconds.

| Scenario | Incidents | Anomalous samples |
|---|---:|---:|
| CPU high spike, low, 15s | 16 | 240 |
| CPU high sustained step, medium, 60s | 7 | 420 |
| CPU low sustained step, high, 180s | 18 | 3,240 |
| CPU low sustained step, medium, 60s | 10 | 600 |
| RAM high spike, low, 15s | 18 | 270 |
| RAM high sustained step, medium, 60s | 5 | 300 |
| RAM low sustained step, high, 180s | 17 | 3,060 |
| RAM low sustained step, medium, 60s | 12 | 720 |
| TPS high spike, low, 15s | 15 | 225 |
| TPS high sustained step, medium, 60s | 6 | 360 |
| TPS low sustained step, high, 180s | 16 | 2,880 |
| TPS low sustained step, medium, 60s | 10 | 600 |

Gradual drift, repeated fluctuations, combined multi-metric incidents, and anomalies explicitly defined relative to a session were not generated. No incident crosses a split. The benchmark therefore does not meet the full scenario breadth originally requested.

## Dataset quality and split integrity

The 270,000 telemetry rows and corresponding ground-truth rows have unique timestamps and IDs, no null metric/label fields, no invalid label values, and no timestamp-order violations. Every label row matches a telemetry sample; all anomaly labels have an incident ID, type, and valid start/end bounds. All 300 buckets have exactly 900 samples. SQLite integrity check returned `ok`.

The generated bucket assignments and sample splits are incident-grouped:

| Split | Buckets | Incidents | Samples | Anomalous samples |
|---|---:|---:|---:|---:|
| Development | 180 | 90 | 162,000 | 6,630 |
| Validation | 60 | 30 | 54,000 | 3,240 |
| Final test | 60 | 30 | 54,000 | 3,045 |

Validation was not used for threshold tuning, and the final test split was not used to tune or change any detector. These generated splits are for evaluation bookkeeping; detector reference/training data remained separate. In particular, Isolation Forest's documented reference source is the separate Phase 11.15 history database, not the generated test data.

## Evaluation protocol and comparability

The primary common population is **15-minute bucket × metric**: 60 held-out buckets × three metrics = 180 decisions. Each detector's own result is compared to the same Phase 11.17 ground-truth labels. The row label is anomalous only for the affected metric in an incident bucket; the other two metric rows remain normal.

- **Phase 11.18:** Its native decision uses rolling 60-second windows at 15-second strides. The adapter evaluates those windows and emits one bucket-metric result for the common comparison. Thus its reported confusion matrix is bucket-metric level, not a claim that the detector natively evaluates only 15-minute buckets.
- **Phase 11.10:** Uses the existing completed 15-minute metric-bucket decision and frozen configuration.
- **Isolation Forest (Phase 11.17):** Uses its existing completed-bucket multivariate result. That single bucket result is compared with each of the three metric labels in that bucket for the common bucket-metric table; this is an adapter-level mapping, not three independent Isolation Forest decisions.

Scores and threshold fields are reported as emitted by each detector and are not directly comparable across detector implementations. Statuses below come from detector output; they were not recomputed from scores. A supplementary incident-bucket view uses “any metric anomalous” as the bucket truth and “any metric detector alert” as the bucket prediction.

## Held-out test results

### Common bucket-by-metric population

| Detector | TP | FP | TN | FN | Precision | Recall | F1 | Accuracy | False-positive rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Phase 11.18 | 0 | 0 | 150 | 30 | N/A* | 0.0000 | 0.0000 | 0.8333 | 0.0000 |
| Phase 11.10 | 2 | 1 | 149 | 28 | 0.6667 | 0.0667 | **0.1212** | 0.8389 | 0.0067 |
| Isolation Forest | 0 | 0 | 150 | 30 | N/A* | 0.0000 | 0.0000 | 0.8333 | 0.0000 |

`*` Precision is mathematically undefined when a detector makes no positive predictions. The reported F1 convention is zero in that case.

There are 30 anomalous and 150 normal metric decisions in the test set. Phase 11.10 detected two anomalous metric-buckets and raised one false positive. Phase 11.18 and Isolation Forest made no positive predictions. The 83.33% accuracy for the latter two is driven by the 150 normal rows and should not be read as useful anomaly detection.

### Supplementary bucket-level and incident-level results

| Detector | Bucket TP | Bucket FP | Bucket TN | Bucket FN | Incident detection |
|---|---:|---:|---:|---:|---:|
| Phase 11.18 | 0 | 0 | 30 | 30 | 0/30 |
| Phase 11.10 | 2 | 1 | 29 | 28 | 2/30 |
| Isolation Forest | 0 | 0 | 30 | 30 | 0/30 |

The two Phase 11.10 true-positive incidents were `cpu_low_sustained_step_high_180s` and `ram_low_sustained_step_high_180s`. Other test-set types had no detected incidents. The test split contained no instances of `ram_high_sustained_step_medium_60s`, `tps_high_spike_low_15s`, or `tps_low_sustained_step_medium_60s`; results for those types cannot be inferred from this test.

| Test anomaly type | Incidents | Phase 11.18 detected | Phase 11.10 detected | Isolation Forest detected |
|---|---:|---:|---:|---:|
| CPU high spike, low, 15s | 4 | 0 | 0 | 0 |
| CPU high sustained step, medium, 60s | 4 | 0 | 0 | 0 |
| CPU low sustained step, high, 180s | 5 | 0 | 1 | 0 |
| CPU low sustained step, medium, 60s | 1 | 0 | 0 | 0 |
| RAM high spike, low, 15s | 3 | 0 | 0 | 0 |
| RAM high sustained step, medium, 60s | 0 | N/A | N/A | N/A |
| RAM low sustained step, high, 180s | 5 | 0 | 1 | 0 |
| RAM low sustained step, medium, 60s | 4 | 0 | 0 | 0 |
| TPS high spike, low, 15s | 0 | N/A | N/A | N/A |
| TPS high sustained step, medium, 60s | 1 | 0 | 0 | 0 |
| TPS low sustained step, high, 180s | 3 | 0 | 0 | 0 |
| TPS low sustained step, medium, 60s | 0 | N/A | N/A | N/A |

This table reports incident detections on the test split, not sample-level recall. `N/A` means the type was not represented in test.

### Test results by session

Each session has 20 buckets, including 10 incident and 10 normal buckets (60 bucket-metric rows).

| Session | Detector | Metric TP/FP/TN/FN | Incident detection |
|---|---|---:|---:|
| Opening | Phase 11.18 | 0/0/50/10 | 0/10 |
| Opening | Phase 11.10 | 0/0/50/10 | 0/10 |
| Opening | Isolation Forest | 0/0/50/10 | 0/10 |
| Active/midday | Phase 11.18 | 0/0/50/10 | 0/10 |
| Active/midday | Phase 11.10 | 1/1/49/9 | 1/10 |
| Active/midday | Isolation Forest | 0/0/50/10 | 0/10 |
| Closing | Phase 11.18 | 0/0/50/10 | 0/10 |
| Closing | Phase 11.10 | 1/0/50/9 | 1/10 |
| Closing | Isolation Forest | 0/0/50/10 | 0/10 |

### Development and validation summary

These are not the ranking population; the final test table above is primary.

| Split | Detector | TP/FP/TN/FN | Precision | Recall | F1 | Accuracy |
|---|---|---:|---:|---:|---:|---:|
| Development | Phase 11.18 | 0/0/450/90 | N/A* | 0.0000 | 0.0000 | 0.8333 |
| Development | Phase 11.10 | 5/0/450/85 | 1.0000 | 0.0556 | 0.1053 | 0.8426 |
| Development | Isolation Forest | 0/0/450/90 | N/A* | 0.0000 | 0.0000 | 0.8333 |
| Validation | Phase 11.18 | 1/0/150/29 | 1.0000 | 0.0333 | 0.0645 | 0.8389 |
| Validation | Phase 11.10 | 2/0/150/28 | 1.0000 | 0.0667 | 0.1250 | 0.8444 |
| Validation | Isolation Forest | 0/0/150/30 | N/A* | 0.0000 | 0.0000 | 0.8333 |

Across all 900 bucket-metric decisions, the outputs were Phase 11.18: TP/FP/TN/FN `1/0/750/149`, F1 `0.0132`; Phase 11.10: `9/1/749/141`, F1 `0.1125`; Isolation Forest: `0/0/750/150`, F1 `0.0000`. This is descriptive only; it includes development/validation and is not the held-out ranking.

## Processing time and latest test decisions

The Phase 11.18 adapter completed 900 bucket-metric outputs in 6.683 seconds; the separate test-window latency-analysis pass took 0.453 seconds. It examined 1,710 qualifying incident rolling windows (57 per incident bucket) and had zero qualifying incident detections, so detection latency is unavailable. Separate Phase 11.10 and Isolation Forest per-model processing times were not recorded. The result exports do not contain per-detection execution timestamps for those two detectors, so latency is unavailable rather than inferred from the bucket duration.

The latest test bucket was `2026-12-23 03:45:00Z–04:00:00Z` (opening session), with a labelled RAM-low incident from `03:48:33Z` to `03:51:33Z`. The detector outputs for that bucket were:

| Detector | Metric | Decision | Score | Threshold |
|---|---|---|---:|---:|
| Phase 11.18 (60s window) | CPU, window ending 03:49:00Z | NORMAL | 2.1383 | 4.0 |
| Phase 11.18 (60s window) | RAM, window ending 03:50:45Z | NORMAL | 5.1618 | 4.0 |
| Phase 11.18 (60s window) | TPS, window ending 03:51:45Z | NORMAL | 43.7937 | 4.0 |
| Phase 11.10 (completed bucket) | CPU | NORMAL | 5.4675 | 5.5562 |
| Phase 11.10 (completed bucket) | RAM | NORMAL | 22.3824 | 6.5698 |
| Phase 11.10 (completed bucket) | TPS | NORMAL | 7.3685 | 6.4283 |
| Isolation Forest (joint completed bucket) | CPU/RAM/TPS | NORMAL | -0.0320 | N/A |

The rolling-window end times are derived from the exported window-start offsets plus 60 seconds. Phase 11.10 and Isolation Forest use the completed bucket; their actual execution timestamps are not present in the export. Detector decisions above are the recorded outputs even where the numeric score and threshold appear non-comparable.

## Limitations and conclusion

1. **Narrow performance result:** Phase 11.10 ranks first by test F1 (0.1212), but detects only 2 of 30 incidents (6.67% incident recall) and has one false positive. This is not sufficient evidence to claim general superiority.
2. **Synthetic scope:** Labels come from controlled generator incidents, not independent ground truth from a real exchange. The dataset omits several requested anomaly types and does not establish real-world CPU/RAM/TPS correlation fidelity.
3. **Sparse type coverage:** The final test has only 30 incidents across nine of 12 generated types; three types have no test examples.
4. **Different detector mechanisms:** Phase 11.18's rolling windows, Phase 11.10's metric buckets, and Isolation Forest's joint bucket output are mapped to a common bucket-metric view. The mapping is disclosed above; it is not an assertion that the native decision units are identical.
5. **Unavailable latency:** Per-model execution and detection timestamps are not present for Phase 11.10 or Isolation Forest. No latency has been fabricated.

**Conclusion:** Phase 11.10 performed best on this particular held-out synthetic evaluation by F1, precision, recall and incident detections. Isolation Forest and Phase 11.18 did not detect a test incident in the common adapter output. Given Phase 11.10's low recall and the dataset limitations, the evidence supports only a benchmark-specific ranking, not a general detector-quality claim.

## Integrity and artifacts

The benchmark was written to new, clearly named files. The designated Phase 11.20 demo telemetry database and both detector sidecars were re-hashed after generation; their hashes match those recorded during the initial read-only comparison. The Phase 11.15 reference DB, frozen Phase 11.10 config, and evaluator source were not targeted for writes; their current hashes are recorded in the metadata file.

- Dataset: [latest_large_dataset_comparison_20261106.sqlite3](../data/latest_large_dataset_comparison_20261106.sqlite3)
- Dataset metadata and SHA-256 manifest: [latest_large_dataset_comparison_20261106.metadata.json](../data/latest_large_dataset_comparison_20261106.metadata.json)
- Phase 11.17 evaluation export: [latest_large_dataset_comparison_20261106.raw.csv](../data/latest_large_dataset_comparison_20261106.raw.csv)
- Phase 11.17 generation/evaluation metadata: [latest_large_dataset_comparison_20261106.raw.json](../data/latest_large_dataset_comparison_20261106.raw.json)
- Phase 11.18 adapter output: [latest_large_dataset_comparison_20261106.phase11_18.csv](../data/latest_large_dataset_comparison_20261106.phase11_18.csv)
