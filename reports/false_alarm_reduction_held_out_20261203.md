# False-Alarm Reduction: Held-Out Results

Protocol `false_alarm_reduction_20261203`; SHA-256 `22ad6a214b90cbf0922fbd12d0efdfd6bd2534c60f0bf9a3f534d56a1d052f3c`.
Frozen design selection: **C5**.
All nine source series had prior aggregate evaluation exposure; this split is not blind.
Procedural deviation: the single held-out execution computed all eight candidates internally, though only C0 and frozen C5 were emitted or used. No held-out result was used to retune or reselect, and no rerun was made; treat this comparison as descriptive rather than strictly confirmatory.

## Pooled held-out comparison

| Candidate | False-alarm episodes/hour | False-alarm minutes/hour | Detected / total windows |
|---|---:|---:|---:|
| C0 | 0.3065 | 3.5024 | 4 / 7 |
| C5 | 0.1951 | 2.8425 | 4 / 7 |

## Per-series held-out comparison

| Series | C0 episodes/hour | Selected episodes/hour | C0 minutes/hour | Selected minutes/hour | C0 windows | Selected windows |
|---|---:|---:|---:|---:|---:|---:|
| realAWSCloudwatch/ec2_cpu_utilization_53ea38.csv | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0/2 | 0/2 |
| realAWSCloudwatch/ec2_cpu_utilization_77c1ca.csv | 0.6133 | 0.5491 | 7.9271 | 7.2380 | 1/1 | 1/1 |
| realAWSCloudwatch/ec2_cpu_utilization_ac20cd.csv | 0.2993 | 0.0143 | 1.8205 | 0.6332 | 1/1 | 1/1 |
| realAWSCloudwatch/ec2_cpu_utilization_fe7f93.csv | 0.3138 | 0.2175 | 4.2651 | 3.5021 | 2/3 | 2/3 |

## Frozen synthetic scenario comparison

C0: 21 detected, 39 missed; mean detection delay 64.29 s.
Selected: 12 detected, 48 missed; mean detection delay 72.50 s.
Any miss regression: **True**. Any mean-delay regression: **True**. Informational, irrespective of held-out success.

## Conclusion

No change recommended: C5 failed the pre-registered 25% false-alarm-minutes/hour reduction criterion. The procedural deviation further weakens confirmatory interpretation.

## Limitations

- All nine series' aggregate results were already seen; held-out is not blind and only prevents selecting among new candidates on the same data.
- NAB anomaly labels are noisy and may omit real anomalies or include normal behavior.
- The NAB series have no market-session structure; pseudo-slots are computational chunks, not trading sessions.
- Nine series is a small sample and does not establish production performance.
- Forward-filled coarse telemetry, unavailable production reference-history construction, and unmeasured operational constraints limit interpretation.
