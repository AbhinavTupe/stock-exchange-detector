# Phase 11.18 Real-Data Evaluation Sources

The evaluation data is from Numenta Anomaly Benchmark (NAB), pinned to commit
[`ea702d75cc2258d9d7dd35ca8e5e2539d71f3140`](https://github.com/numenta/NAB/commit/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140).
All files below were downloaded from the corresponding raw-file URL at that
commit. SHA-256 values are over the downloaded bytes.

**License:** MIT, copyright Numenta Inc. (2014-2024). See the
[license at the pinned revision](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/LICENSE.txt).
The license notice and permission terms apply to redistributed source files.
The downloaded data is kept under ignored `data/external/nab/` and is not
tracked in this repository.

| Source file | SHA-256 |
|---|---|
| [realKnownCause/cpu_utilization_asg_misconfiguration.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realKnownCause/cpu_utilization_asg_misconfiguration.csv) | `58ba65dc0737cfbac11b51514476d50c438d44011232144bb8d93f392df58f9f` |
| [realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realAWSCloudwatch/ec2_cpu_utilization_24ae8d.csv) | `ab446fbd8b9f37507eb2fdb06315826d8daeef02e241133ce06e0ee571ba53d9` |
| [realAWSCloudwatch/ec2_cpu_utilization_53ea38.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realAWSCloudwatch/ec2_cpu_utilization_53ea38.csv) | `8942e498de7b40f1b4a6d802755592c09b8fb73ce8f658763a09cb9ea1ea94ac` |
| [realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realAWSCloudwatch/ec2_cpu_utilization_5f5533.csv) | `01613e6f632d067f11a5dfd40a188b0789752b388d9bc77a398bd06333878a76` |
| [realAWSCloudwatch/ec2_cpu_utilization_77c1ca.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realAWSCloudwatch/ec2_cpu_utilization_77c1ca.csv) | `90ceabd570b449241ee24ff8a116a793979b7671ce4490707311bfea0e0aae1f` |
| [realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realAWSCloudwatch/ec2_cpu_utilization_825cc2.csv) | `d768419037c9db269343822957314f57ee21a7d9a4d41df2add0d1ba45ba84de` |
| [realAWSCloudwatch/ec2_cpu_utilization_ac20cd.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realAWSCloudwatch/ec2_cpu_utilization_ac20cd.csv) | `749a15c2e1a4543c21fee9cbf3338cd8a7ed5f5f8a1308b9b099b06c2c66e66b` |
| [realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realAWSCloudwatch/ec2_cpu_utilization_c6585a.csv) | `d936cea74682ed43ac96b778352d7de294c0b0c168f4a7e6817162346cdb28c1` |
| [realAWSCloudwatch/ec2_cpu_utilization_fe7f93.csv](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/data/realAWSCloudwatch/ec2_cpu_utilization_fe7f93.csv) | `f3433f8171f4dcea86c0c7af9996d0f166f812fa0f4567f1d5cd85d2d2cd69b4` |
| [labels/combined_windows.json](https://raw.githubusercontent.com/numenta/NAB/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140/labels/combined_windows.json) | `1e1fbc4601321aad8d0f8b3784c8134299379f68f6c1f7777565f8ffd57ab6b1` |

CPU datasets are mapped only to detector metric `cpu`. Network-byte and
request-latency series were not treated as CPU, RAM, or TPS and were excluded
because Phase 11.18 has no semantically corresponding network or latency
metric. Evaluation protocol and resampling/label policies are frozen in
[`phase11_18_real_data_protocol_20261203.json`](../reports/phase11_18_real_data_protocol_20261203.json).
