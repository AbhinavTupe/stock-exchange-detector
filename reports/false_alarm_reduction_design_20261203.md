# False-Alarm Reduction: Design Results

Protocol `false_alarm_reduction_20261203`; SHA-256 `22ad6a214b90cbf0922fbd12d0efdfd6bd2534c60f0bf9a3f534d56a1d052f3c`.
The fixed design split was evaluated first; the selected candidate was frozen before held-out data was loaded.

## Pooled design metrics

| Candidate | False-alarm episodes/hour | False-alarm minutes/hour | Detected / total windows |
|---|---:|---:|---:|
| C0 | 0.6972 | 7.2836 | 4 / 6 |
| C1 | 0.6661 | 6.7941 | 4 / 6 |
| C2 | 0.9505 | 6.3168 | 3 / 6 |
| C3 | 0.6935 | 7.3984 | 4 / 6 |
| C4 | 0.6559 | 7.0630 | 4 / 6 |
| C5 | 0.5745 | 6.3317 | 4 / 6 |
| C6 | 0.6375 | 6.5947 | 4 / 6 |
| C7 | 0.6420 | 6.6435 | 4 / 6 |

## Per-series design metrics

| Candidate | Series | False-alarm episodes/hour | False-alarm minutes/hour | Detected / total windows |
|---|---|---:|---:|---:|
| C0 | realKnownCause/cpu_utilization_asg_misconfiguration.csv | 1.1014 | 12.9386 | 1 / 1 |
| C0 | realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | 0.0000 | 0.0000 | 0 / 2 |
| C0 | realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | 0.5417 | 1.7177 | 2 / 2 |
| C0 | realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | 0.4766 | 2.3978 | 1 / 1 |
| C0 | realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | 0.0000 | 0.0000 | 0 / 0 |
| C1 | realKnownCause/cpu_utilization_asg_misconfiguration.csv | 1.0998 | 12.1208 | 1 / 1 |
| C1 | realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | 0.0000 | 0.0000 | 0 / 2 |
| C1 | realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | 0.3493 | 1.4683 | 2 / 2 |
| C1 | realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | 0.4065 | 2.1359 | 1 / 1 |
| C1 | realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | 0.0000 | 0.0000 | 0 / 0 |
| C2 | realKnownCause/cpu_utilization_asg_misconfiguration.csv | 1.6233 | 11.3078 | 1 / 1 |
| C2 | realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | 0.0000 | 0.0000 | 0 / 2 |
| C2 | realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | 0.3742 | 1.2723 | 1 / 2 |
| C2 | realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | 0.4591 | 1.9037 | 1 / 1 |
| C2 | realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | 0.0000 | 0.0000 | 0 / 0 |
| C3 | realKnownCause/cpu_utilization_asg_misconfiguration.csv | 1.1006 | 13.0337 | 1 / 1 |
| C3 | realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | 0.0000 | 0.0000 | 0 / 2 |
| C3 | realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | 0.5346 | 1.8674 | 2 / 2 |
| C3 | realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | 0.4556 | 2.8052 | 1 / 1 |
| C3 | realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | 0.0000 | 0.0000 | 0 / 0 |
| C4 | realKnownCause/cpu_utilization_asg_misconfiguration.csv | 1.0905 | 12.7640 | 1 / 1 |
| C4 | realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | 0.0000 | 0.0000 | 0 / 2 |
| C4 | realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | 0.3956 | 1.4095 | 2 / 2 |
| C4 | realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | 0.3154 | 1.5988 | 1 / 1 |
| C4 | realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | 0.0000 | 0.0000 | 0 / 0 |
| C5 | realKnownCause/cpu_utilization_asg_misconfiguration.csv | 1.0882 | 11.9448 | 1 / 1 |
| C5 | realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | 0.0000 | 0.0000 | 0 / 2 |
| C5 | realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | 0.0000 | 0.0000 | 2 / 2 |
| C5 | realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | 0.0175 | 0.4118 | 1 / 1 |
| C5 | realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | 0.0000 | 0.0000 | 0 / 0 |
| C6 | realKnownCause/cpu_utilization_asg_misconfiguration.csv | 1.0889 | 11.9533 | 1 / 1 |
| C6 | realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | 0.0000 | 0.0000 | 0 / 2 |
| C6 | realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | 0.2958 | 1.2161 | 2 / 2 |
| C6 | realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | 0.2628 | 1.4298 | 1 / 1 |
| C6 | realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | 0.0000 | 0.0000 | 0 / 0 |
| C7 | realKnownCause/cpu_utilization_asg_misconfiguration.csv | 1.0882 | 11.9879 | 1 / 1 |
| C7 | realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv | 0.0000 | 0.0000 | 0 / 2 |
| C7 | realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv | 0.3172 | 1.3026 | 2 / 2 |
| C7 | realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv | 0.2838 | 1.6076 | 1 / 1 |
| C7 | realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv | 0.0000 | 0.0000 | 0 / 0 |

## Frozen selection

Selected **C5** using design data only. See the selection freeze JSON for the rule and exact selected metrics.

## Limitations

- All nine series' aggregate results were already seen; held-out is not blind and only prevents selecting among new candidates on the same data.
- NAB anomaly labels are noisy and may omit real anomalies or include normal behavior.
- The NAB series have no market-session structure; pseudo-slots are computational chunks, not trading sessions.
- Nine series is a small sample and does not establish production performance.
- Forward-filled coarse telemetry, unavailable production reference-history construction, and unmeasured operational constraints limit interpretation.
