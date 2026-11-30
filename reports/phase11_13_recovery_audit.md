# Phase 11.13 — Original Evaluation Data Recovery Audit

**Audit date:** 2026-11-06  
**Workspace:** `C:\Users\abhin\OneDrive\Desktop\Ariviti Stock Exchange`  
**Decision:** **NOT RECOVERED. Do not represent any located file as the original Phase 11.8 raw dataset.**

## Executive finding

No exact or partial copy of the Phase 11.8 raw dataset was found. The original two disposable evaluation databases are absent at the temporary paths recorded in the official manifest, and the accessible archives and local databases contain only other datasets or decision summaries. Thus **0 of 1,755,000 raw samples are recovered**; all 1,755,000 are missing as raw input. No candidate was copied, and no replacement data was generated.

The audit inventoried 103 possible/evidence files: **0 `EXACT_RECOVERY`, 0 `PARTIAL_RECOVERY`, 101 `MISMATCH`, and 2 `NOT_VERIFIABLE`**. Full paths, sizes, SHA-256 values, per-file measurements, and classifications are in [phase11_13_candidate_inventory.csv](./phase11_13_candidate_inventory.csv). The structured result is [phase11_13_recovery_manifest.json](./phase11_13_recovery_manifest.json).

## Official target, from the Phase 11.8 manifest

The source of truth is [phase11_8_validation.json](./phase11_8_validation.json), SHA-256 `328082970873cbec17e08230947e6a8fd9777572ce8a474e6b2c81b8c88b6079`.

| Partition | Dates (trading dates) | Trading days per seed | Samples |
|---|---|---:|---:|
| Calibration | 2026-06-10–2026-06-30 | 14 | 630,000 |
| Normal control | 2026-07-01–2026-07-14 | 10 | 450,000 |
| Incident holdout | 2026-07-15–2026-08-04 | 15 | 675,000 |
| **Total** | **39 days per seed** | **39** | **1,755,000** |

The two seeds are **11501 and 11502**. The manifest identifies `telemetry.generator.generate_sample`, the project 2026 market calendar, 1-second sampling, 22,500 samples per trading day, 900 samples per 15-minute bucket, and independent random streams `seed*100+1` (calibration), `seed*100+2` (normal), and `seed*100+3` (incident). CPU, RAM, and TPS are present in the generated sample schema.

Ground truth is an external schedule, not a telemetry input label: 612 incidents (306 per seed; 204 per metric) are recorded in the manifest along with incident attributes and overlapping decision summaries. The manifest reports 500/500 complete normal-control buckets and 750/750 complete incident-holdout buckets, each with 100% minimum/maximum coverage and zero injected-sample markers. It does **not** preserve explicit raw-row missing/duplicate totals or a raw-dataset checksum. Its two recorded SQLite hashes are post-evaluation database hashes, not hashes of the missing raw dataset.

## Search performed

- **Project tree and parent:** recursively searched the workspace, its `data`, `backups`, `evaluations`, `reports`, and telemetry areas, and the OneDrive Desktop parent for Phase 11.8 names, seeds, expected date strings, databases, archives, and data exports. The only Phase 11.8-named files are reports/decision evidence; no original raw CSV, JSONL, Parquet, SQL export, or evaluation database was found.
- **Local OneDrive sync:** recursively screened the OneDrive tree, including Desktop, Documents, Pictures, Scans, and Attachments. The 155,510,715-byte [OneDrive project archive](<../../Ariviti Stock Exchange.zip>) has 11,221 members. Outside its virtual environment it contains the same historical/demo/reference databases and reference CSVs found in the workspace; no Phase 11.8 raw dataset or original runner. Its SHA-256 is `3c17f1ea563ed9b1a122f232f5a3891f813e3da773db4e7bf8e8ae6988376cde`.
- **Recycle Bin:** inspected accessible file metadata and ZIP contents. The deleted 4,609,118-byte [older project archive](C:/%24Recycle.Bin/S-1-5-21-3658031296-4003508057-3820288150-1001/%24RECDGG2.zip) originated as `C:\Users\abhin\OneDrive\Desktop\Ariviti Stock Exchange.zip`; its 161 members contain earlier project data, not Phase 11.8 raw data. Two other visible ZIPs were InsightIQ archives and unrelated.
- **Temporary evaluation locations:** checked `%LOCALAPPDATA%\Temp` and `C:\Windows\Temp`, including names matching Ariviti, Phase 11.8, and both seeds. Six Ariviti-named temp folders contained 60 SQLite files, all fixture/demo-scale: 50 have 2,700 telemetry rows, five have 2,500, four have 2,100, and one has 2,729. A further 29 Phase 11-named temporary databases include older Phase 11.3–11.6 evaluation/demo artifacts. The largest relevant files are still wrong-period data: Phase 11.4 has 1,342,039 samples (2026-10-11–2026-10-27), Phase 11.5a has 1,428,439 (2026-10-11–2026-10-28), Phase 11.5b has 1,350,139 (2026-10-11–2026-11-04), and Phase 11.5c has 1,376,239 (2026-10-11–2026-11-05). These do not match Phase 11.8 seeds, dates, or partition sizes. No `ariviti-phase11_8-*` directory or original evaluation DB remains. All 89 temporary Ariviti/Phase 11 files are listed individually in the candidate CSV.
- **Git:** neither the workspace nor its parent is a Git repository; `git rev-parse` failed at both locations. There is no project Git history, branch, tag, or tracked/untracked inventory to recover. The OneDrive cloud version-history service was not available through the local filesystem/tools used for this audit. Some unrelated sibling-project `.pytest_cache`/`.pytest_tmp` locations denied access; no relevant Ariviti path was among them.

## Candidate verification

The following summaries describe the actual content, not filename matches. Full SHA-256 hashes and per-file measurements for all candidates, including the 89 temporary Ariviti/Phase 11 databases, are in the CSV inventory.

| Candidate | Measured content | Classification |
|---|---|---|
| [historical_synthetic_7d.db](../data/historical_synthetic_7d.db) | 334,479,360 bytes; SHA-256 `e84f15630dc9ed97ed33c70275939f2b1e6e873d9d94b3c1c86e14355239064d`; 604,800 one-second rows, 2026-10-25T18:30Z–2026-11-01T18:29:59Z; CPU/RAM/TPS all populated; seed 7112026; no Phase 11.8 incident schedule. No missing or duplicate timestamps in its 7-day sequence; 672 complete 900-second windows can be formed, but they are not the target dates or partitions. | `MISMATCH` |
| [simulation_60x.db](../data/simulation_60x.db) | 14,946,304 bytes; SHA-256 `c5dc43af8656360381ccf6afc7afbd1b425b5e4e3e91ab1fc47f06cddb8953d5`; 26,181 telemetry rows dated 2026-11-03; accelerated demo simulation with event/injection tables. All three metrics are populated; no Phase 11.8 labels or schedule. | `MISMATCH` |
| [telemetry.db](../data/telemetry.db) | 536,576 bytes; SHA-256 `fc98c8abea19b247c76569e7f9b4b20b6737063327d5c97e8d1f88f31bfe79bb`; 478 irregular application telemetry rows, 2026-10-27–2026-11-02; all three metrics present, but large time gaps and no Phase 11.8 schedule. | `MISMATCH` |
| [telemetry-pre-phase3-5b-20261029-122431.db](../data/backups/telemetry-pre-phase3-5b-20261029-122431.db) | 57,344 bytes; SHA-256 `58ce5f6fc492d51df5ca301c7da959071c83746d1cb3d828a7bd7c8efbcbfd51`; 51 sparse rows on 2026-10-27; all three metrics present, no Phase 11.8 schedule. | `MISMATCH` |
| [reference_v1/samples.csv](../data/reference_v1/samples.csv) and [reference_v2/samples.csv](../data/reference_v2/samples.csv) | 20,160 and 50,400 rows, respectively; 60-second sampling; CPU/RAM/TPS present. | `MISMATCH` |
| [reference_v3/samples.csv](../data/reference_v3/samples.csv), [reference_v4/samples.csv](../data/reference_v4/samples.csv), [reference_v5/samples.csv](../data/reference_v5/samples.csv), and [reference_v6/samples.csv](../data/reference_v6/samples.csv) | 60,480 rows each; 60-second sampling; CPU/RAM/TPS present. No file contains the Phase 11.8 one-second raw input or its incident schedule. | `MISMATCH` |
| [phase11_8_validation.json](./phase11_8_validation.json) | 1,314,054-byte validation/decision manifest; includes 612 incident cases and persisted bucket-decision summaries, but no raw sample rows. | `NOT_VERIFIABLE` |
| [phase11_10_evaluation.json](./phase11_10_evaluation.json) | 1,352,021-byte evaluation/replay report; decisions and replay audit, not raw telemetry. SHA-256 `4085e74abc106791fba7539434b14add661549ffa27f7c39eb998dbe861ecc34`. | `NOT_VERIFIABLE` |
| Project ZIPs, 60 scenario fixtures, and 29 other Phase 11 temp databases | ZIP members and database schemas, counts, dates, intervals, and hashes were checked. The scenario fixtures have at most 2,729 rows; the larger Phase 11 databases are from October–December 2026 and do not match the target seeds, dates, or partitions. | `MISMATCH` |

The reference CSVs are explicitly excluded by the recovery rules. Their 60-second values cannot reproduce the original one-second samples. The historical, live, demo, backup, and temporary fixture databases likewise do not match the expected seeds, dates, partition sizes, or source protocol. No files were copied from these locations.

## Decision evidence and reconstruction feasibility

The Phase 11.8 manifest preserves its 612 incident-level cases and decision summaries, but the original disposable DB files are absent at both recorded paths. The later [Phase 11.10 report](./phase11_10_evaluation.json) states that its replay is not equivalent to the original: it reports **29 decision disagreements out of 612** and explains that original baseline-row selection and anomaly-exclusion history are unavailable.

**Raw synthetic regeneration is technically plausible in principle**, because the seeds, date splits, RNG stream assignments, generator source, incident schedule, and perturbation definitions are retained. The archived and current `telemetry/generator.py` have the same SHA-256 (`3b93b321c62a3eb8e9b22ef9243df617b2aa89841ad4f2393ae3f6bda846c6df`). However, the original Phase 11.8 runner/runtime snapshot and raw-data checksum are absent, so a newly generated stream cannot presently be certified bit-for-bit identical. This is potential deterministic reconstruction, **not recovery**. No reconstruction was performed.

## Final recommendation and integrity

The complete original raw dataset was **not recovered**, so there is no exact location for Phase 11.8 input data and Phase 11.14 frozen-detector head-to-head evaluation should **not** proceed on the basis of recovered data. The missing raw input is all 1,755,000 samples; persisted decision records are not a substitute. If reconstruction is authorized later, keep it separate, label it as regenerated, and validate it against the full original protocol before calling it equivalent.

No recovery directory was created because no exact or partial raw-data candidate qualified. Original database/archive contents were read-only; the detector, Phase 11.10, worker, API, dashboard, and databases were not modified; no thresholds were tuned.
