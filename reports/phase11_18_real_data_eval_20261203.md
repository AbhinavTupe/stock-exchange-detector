# Phase 11.18 Real-Data Evaluation

Protocol `phase11_18_real_data_eval_20261203`; NAB commit `ea702d75cc2258d9d7dd35ca8e5e2539d71f3140`.
CPU time series only. Network and request-latency series were not mapped to CPU.

## Per-series results

| Series | Setting | FP episodes | Normal hours | False alarms/hour | In-window alarms | Detected windows | Missed windows | Recall | Mean detection delay (s) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| realKnownCause/cpu_utilization_asg_misconfiguration.csv | current | 1416 | 1285.67 | 1.101 | 19780 | 1/1 | 0 | 1.0 | 2160.0 |
| realKnownCause/cpu_utilization_asg_misconfiguration.csv | scenario_selected | 1440 | 1331.58 | 1.081 | 21341 | 1/1 | 0 | 1.0 | 2130.0 |
| realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | current | 0 | 280.62 | 0.000 | 0 | 0/2 | 2 | 0.0 | n/a |
| realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | scenario_selected | 0 | 290.64 | 0.000 | 0 | 0/2 | 2 | 0.0 | n/a |
| realAWSCloudwatch/ec2_cpu_utilization_53ea38.csv | current | 0 | 280.61 | 0.000 | 0 | 0/2 | 2 | 0.0 | n/a |
| realAWSCloudwatch/ec2_cpu_utilization_53ea38.csv | scenario_selected | 0 | 290.64 | 0.000 | 0 | 0/2 | 2 | 0.0 | n/a |
| realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | current | 152 | 280.60 | 0.542 | 832 | 2/2 | 0 | 1.0 | 15795.0 |
| realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | scenario_selected | 224 | 290.63 | 0.771 | 1246 | 2/2 | 0 | 1.0 | 15772.5 |
| realAWSCloudwatch/ec2_cpu_utilization_77c1ca.csv | current | 172 | 280.46 | 0.613 | 1899 | 1/1 | 0 | 1.0 | 1215.0 |
| realAWSCloudwatch/ec2_cpu_utilization_77c1ca.csv | scenario_selected | 176 | 290.48 | 0.606 | 1963 | 1/1 | 0 | 1.0 | 1215.0 |
| realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | current | 136 | 285.36 | 0.477 | 2211 | 1/1 | 0 | 1.0 | 23460.0 |
| realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | scenario_selected | 239 | 295.55 | 0.809 | 2483 | 1/1 | 0 | 1.0 | 23430.0 |
| realAWSCloudwatch/ec2_cpu_utilization_ac20cd.csv | current | 84 | 280.70 | 0.299 | 3968 | 1/1 | 0 | 1.0 | 3360.0 |
| realAWSCloudwatch/ec2_cpu_utilization_ac20cd.csv | scenario_selected | 172 | 290.72 | 0.592 | 4248 | 1/1 | 0 | 1.0 | 630.0 |
| realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | current | 0 | 311.73 | 0.000 | 0 | 0/0 | 0 | n/a | n/a |
| realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | scenario_selected | 0 | 322.87 | 0.000 | 0 | 0/0 | 0 | n/a | n/a |
| realAWSCloudwatch/ec2_cpu_utilization_fe7f93.csv | current | 88 | 280.47 | 0.314 | 1068 | 2/3 | 1 | 0.6666666666666666 | 15960.0 |
| realAWSCloudwatch/ec2_cpu_utilization_fe7f93.csv | scenario_selected | 111 | 290.48 | 0.382 | 1145 | 2/3 | 1 | 0.6666666666666666 | 15930.0 |

## Conclusion

Across 9 CPU series, the pooled outside-window false-alarm rates were 0.574 episodes/hour for current defaults and 0.639 episodes/hour for the frozen scenario-selected setting. Treat this as a descriptive external-data check, not an acceptance result or evidence to change defaults.

## Method and limitations

- CPU-only series are evaluated. Network and request-latency series are excluded because they are not CPU and the detector has no semantically valid network or latency metric.
- NAB anomaly windows are used as supplied; unlabeled anomalies, label imprecision, and normal behavior inside labeled windows cannot be independently ruled out.
- NAB CloudWatch measurements are coarser than one second; forward-fill creates a piecewise-constant one-second representation and can affect persistence and delay.
- Pseudo-slots are not market sessions. Same-slot references are approximated by offsets in consecutive 900-second chunks, without market calendar or structural session semantics.
- No external reference-history construction represents production baseline selection; findings do not establish production performance.

Downloaded source hashes and license are recorded in [the provenance record](../docs/phase11_18_real_data_sources_20261203.md).
