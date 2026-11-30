# Phase 11.9 — Experimental 15-Minute Detector v1

## Evaluation scope

This is an isolated synthetic evaluation. The official detector, API, dashboard, configuration, and databases were not modified.
Calibration thresholds use normal controls only. Development selects the candidate; unseen-seed holdout is evaluated once and is not used for tuning.

## Acceptance gates

- Incident-level recall: at least 80%.
- Zero false positives on independent normal controls.
- Zero false positives at session-transition buckets.
- Median detection delay no greater than 15 minutes.

## Results

| Evaluation | Method | Recall | Detected / total | Normal FPs | Transition FPs | Sample precision | Sample FPR | Median delay (min) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Development | `official_median_mad_replay` | 38.6% | 118/306 | 0 | 0 | 100.0% | 0.00% | 15.0 |
| Development | `within_bucket_evidence` | 100.0% | 306/306 | 5 | 1 | 97.5% | 0.57% | 15.0 |
| Development | `multi_signal_only` | 97.4% | 298/306 | 4 | 0 | 77.6% | 6.44% | 15.0 |
| Development | `session_baseline_only` | 38.9% | 119/306 | 0 | 0 | 100.0% | 0.00% | 15.0 |
| Development | `combined_experimental` | 100.0% | 306/306 | 5 | 1 | 95.7% | 0.99% | 15.0 |
| Phase 11.8 replay | `official_median_mad_replay` | 39.7% | 243/612 | 0 | 0 | 100.0% | 0.00% | 15.0 |
| Phase 11.8 replay | `within_bucket_evidence` | 99.8% | 611/612 | 9 | 2 | 97.8% | 0.50% | 15.0 |
| Phase 11.8 replay | `multi_signal_only` | 97.5% | 597/612 | 6 | 0 | 76.8% | 6.71% | 15.0 |
| Phase 11.8 replay | `session_baseline_only` | 39.2% | 240/612 | 0 | 0 | 100.0% | 0.00% | 15.0 |
| Phase 11.8 replay | `combined_experimental` | 100.0% | 612/612 | 6 | 1 | 96.8% | 0.71% | 15.0 |
| Unseen-seed holdout | `official_median_mad_replay` | 39.5% | 242/612 | 0 | 0 | 100.0% | 0.00% | 15.0 |
| Unseen-seed holdout | `within_bucket_evidence` | 100.0% | 612/612 | 9 | 1 | 97.3% | 0.60% | 15.0 |
| Unseen-seed holdout | `multi_signal_only` | 97.5% | 597/612 | 9 | 2 | 76.1% | 6.99% | 15.0 |
| Unseen-seed holdout | `session_baseline_only` | 39.2% | 240/612 | 0 | 0 | 100.0% | 0.00% | 15.0 |
| Unseen-seed holdout | `combined_experimental` | 100.0% | 612/612 | 6 | 1 | 96.9% | 0.71% | 15.0 |

## Decision

- Development-selected candidate: `None`.
- Unseen-seed acceptance: FAIL.
- Recommendation: Do not integrate. No development-selected candidate passed all unseen-seed acceptance gates.
- Candidate gates failed during development: `within_bucket_evidence`: normal_control_false_positives, session_transition_false_positives; `multi_signal_only`: normal_control_false_positives; `combined_experimental`: normal_control_false_positives, session_transition_false_positives.
- Phase 11.8 replay fidelity: 612 first-window medians matched with 0 mismatches; 29 persisted detection decisions differed. The official baseline uses recent eligible buckets across up to 28 prior trading dates; this replay freezes seven training buckets.
- The Phase 11.8 official baseline is shown as recorded evidence; its original evaluation runner was unavailable, so the replay result is not a reproduction of the complete persisted pipeline.
- Synthetic holdout evidence does not establish production generalization. Do not claim the 80% target unless it passes the independent holdout gates.

Detailed per-incident, per-session, and per-seed results are in `phase11_9_experimental_15m_v1.json`.
