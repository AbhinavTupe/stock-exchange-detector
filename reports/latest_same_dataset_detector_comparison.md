# Latest Persisted Detector Comparison

**Audit time:** 2026-11-06 17:45 IST  
**Mode:** Read-only inspection; no demo database, detector, configuration, or service was changed.

## Database selection and availability

The Phase 11.20 demo runbook names `data/phase11_20_injection_test.sqlite3` as the verified demo instance and identifies `data/phase11_20_live_demo.sqlite3` as a separate general demo database. I therefore used the runbook-designated injection-test instance and its persisted detector sidecars:

- Telemetry: `data/phase11_20_injection_test.sqlite3`
- Phase 11.10 and Isolation Forest: `data/phase11_20_injection_test.experimental-shadow.sqlite3`
- Phase 11.18: `data/phase11_20_injection_test.phase11_18-live.sqlite3`

No API or worker was listening on ports 8000–8004 at inspection time. This is the latest persisted state of the runbook-designated instance, **not a claim that the demo was running or that the records are live**.

## Dataset inspected

- Samples: **155,224**
- Persisted range: **2026-11-06 03:45:00Z–2026-11-07 22:52:03Z**
- Latest stored sample: weekend/off-session, not covered by the detectors' market-session evaluations.
- Latest complete detector bucket: **2026-11-06 09:45:00Z–10:00:00Z**, closing session, 900 unique samples, complete and uncontaminated.
- Data quality: no duplicate timestamps and no null CPU, RAM, or TPS values in the telemetry table.
- Ground-truth tables: **none**. There are 2,730 samples marked `anomaly_injected`, but this is an operational injection marker, not a complete independently adjudicated, per-metric evaluation label set. It is not used to calculate accuracy metrics.

## Latest persisted decisions

| Detector | Evaluation unit and latest time | Metric | Decision | Score | Threshold |
|---|---|---:|---|---:|---:|
| Phase 11.18 | 60-second rolling window, 15-second stride; 2026-11-06 09:28:16Z–09:29:15Z | CPU | NORMAL | 0.1953 | 4.0 |
| Phase 11.18 | Same window | RAM | NORMAL | 0.7785 | 4.0 |
| Phase 11.18 | Same window | TPS | NORMAL | 0.6480 | 4.0 |
| Phase 11.10 | Completed 15-minute bucket, 2026-11-06 09:45Z–10:00Z | CPU | NORMAL | 4.2254 | 6.5389 |
| Phase 11.10 | Same bucket | RAM | NORMAL | 5.0331 | 6.6284 |
| Phase 11.10 | Same bucket | TPS | NORMAL | 4.8779 | 5.5069 |
| Isolation Forest | Completed 15-minute bucket, 2026-11-06 09:45Z–10:00Z | CPU/RAM/TPS joint model | NORMAL | -0.04794 | Not applicable |

Phase 11.10 and Isolation Forest have a recorded result timestamp of 2026-11-06 10:08:12.080892Z. Phase 11.18 stores its evaluation/window timestamps but no separate execution-duration field. Runtime processing duration is therefore unavailable.

Across all persisted decisions in these sidecars (not a common evaluation population), Phase 11.18 recorded 3,858 metric-window decisions (5 anomaly, 3,853 normal); Phase 11.10 recorded 75 metric-bucket decisions (1 anomaly, 74 normal); Isolation Forest recorded 75 metric-bucket decisions (75 normal). These counts are detector-record counts, not accuracy metrics and are not directly comparable.

## Comparison limits and conclusion

The detectors do not evaluate identical decision windows: Phase 11.18 uses overlapping rolling 60-second windows every 15 seconds, while Phase 11.10 and Isolation Forest evaluate completed 15-minute buckets. Their latest persisted decisions also do not end at the same timestamp. The database has no authoritative per-window/per-bucket ground truth, so TP, FP, TN, FN, precision, recall, F1, accuracy, false-positive rate, and incident detection rate are **unavailable**. No detector can fairly be ranked as the best performer from this read-only persisted-state comparison.

The latest recorded decisions are all NORMAL, but this only describes those particular windows/bucket—not the latest off-session telemetry sample or overall detector performance.

## Integrity evidence

The three runbook-designated demo databases were re-hashed after the separate large-benchmark run. Their hashes still match the values recorded during this initial read-only inspection. The inspected telemetry DB and detector sidecars were opened read-only. Their hashes are:

- Telemetry DB: `faf39621f1f2bb2921fcd9ec79de558ecc788e92a6410a3a22d644f49e75b541`
- Phase 11.10 / Isolation Forest sidecar: `6db494c93bb07bc21a0876b3dd5f47f3d5cc2d27c5230893a3e1552289895e38`
- Phase 11.18 sidecar: `c9bba8d52bcf4c74258c520ba4789b89a3b2c15b94db73fc9ae3f8b1888e2956`
