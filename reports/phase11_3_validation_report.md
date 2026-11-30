# Phase 11.3 — Controlled Injection Validation Report

## Outcome

The multi-metric injection capability was added without changing the frozen
detector, baseline, or 15-minute aggregation configuration. All six full-bucket
metric/direction cases, a simultaneous case, all six requested durations, and
the worker-to-API-to-dashboard path were exercised against isolated simulation
data.

## Read-only audit

Before implementation, the existing control was CPU-only, positive-only, and
limited to the legacy API contract. The worker already generated and persisted
CPU-injected samples through its normal path; bucket aggregation recorded
injected samples and baseline selection excluded contaminated history. The
detector required completed buckets and seven eligible same-session, exact-slot
history buckets before making official decisions.

The source audit is recorded in [phase11_3_source_audit.md](./phase11_3_source_audit.md).
The legacy CPU endpoint and schema remain in place.

## Implementation

- Added an additive metric-injection table and API at
  `/api/demo/metric-injection`, with per-metric direction and absolute target,
  scheduled UTC start, duration, execution status, sample counts, timestamps,
  and actual elapsed simulation time.
- Extended the existing dashboard control to select CPU, RAM, and/or TPS,
  HIGH/LOW, targets, duration, and optional local start time.
- The worker still calls the existing generator and persists injected samples
  through the normal worker path. It applies the requested bounded absolute
  target without clamping; invalid values are rejected.
- Legacy CPU API behavior remains covered by tests. Injection samples retain
  their metadata and are excluded from future baseline learning.
- Detector formulas, thresholds, scale floors, lookback, session boundaries,
  and bucket interval are unchanged: CPU 6.0 / 1.0 percentage point; RAM
  6.0 / 1.0 percentage point; TPS 5.0 / 150 TPS.

## Controlled results

The simulation used 44,100 generated baseline samples forming 49 eligible
same-slot buckets across seven trading days. Every injection used the real
worker. The detailed sample, bucket-median, baseline, score, threshold,
decision, and API values are in
[phase11_3_injection_test_matrix.json](./phase11_3_injection_test_matrix.json)
and [phase11_3_duration_analysis.json](./phase11_3_duration_analysis.json).

| Case | Requested / actual duration | Official result |
|---|---:|---|
| CPU HIGH, full bucket | 900 / 900 s | CPU HIGH; RAM/TPS NORMAL |
| CPU LOW, full bucket | 900 / 900 s | CPU LOW; RAM/TPS NORMAL |
| RAM HIGH, full bucket | 900 / 900 s | RAM HIGH; CPU/TPS NORMAL |
| RAM LOW, full bucket | 900 / 900 s | RAM LOW; CPU/TPS NORMAL |
| TPS HIGH, full bucket | 900 / 900 s | TPS HIGH; CPU/RAM NORMAL |
| TPS LOW, full bucket | 900 / 900 s | TPS LOW; CPU/RAM NORMAL |
| Simultaneous CPU/RAM/TPS HIGH | 900 / 900 s | Three separate HIGH decisions |

Duration-specific outcomes demonstrate the aggregation limitation rather than
forcing detections: 30-second CPU HIGH and 300-second CPU LOW remained NORMAL;
450-second RAM HIGH and 600-second RAM LOW were detected; 900-second TPS HIGH
was detected; 1,800-second TPS LOW generated LOW decisions in both completed
buckets. All injected durations matched the actual persisted sample count at
one sample per simulated second.

The full worker run persisted 57,600 telemetry samples, 207 bucket rows, and
96 metric-decision rows for the two target dates. All 13 worker-run injection
records were accounted for, with no pending or active injections at completion.
The JSON retains the actual medians and directional scores, including NORMAL
short-event results.

## API, dashboard, and screenshots

The FastAPI health endpoint returned `ok`; the 15-minute endpoint returned
207 analysis records and the date-filtered dashboard displayed seven completed
Nov. 3 buckets. An interactive dashboard form probe queued and stopped a
CPU-HIGH request; it recorded no samples because the simulation worker had
already stopped. The anomaly screenshots below show decisions produced by the
real worker simulation, not that control-only probe.

- [CPU HIGH](./phase11_3_cpu_high.png)
- [CPU LOW](./phase11_3_cpu_low.png)
- [RAM HIGH](./phase11_3_ram_high.png)
- [RAM LOW](./phase11_3_ram_low.png)
- [TPS HIGH](./phase11_3_tps_high.png)
- [TPS LOW](./phase11_3_tps_low.png)
- [Simultaneous multi-metric HIGH](./phase11_3_simultaneous_multi_metric.png)

Each screenshot shows the persisted target slot, per-metric direction/status,
target and baseline medians, metric-specific score/threshold, readiness, and
coverage. The dashboard control also displayed the selected metric, direction,
target, duration, and execution state.

## Migration and database isolation

`initialize_database` was run on an isolated copy of the existing CPU-era
`data/telemetry.db` schema, which lacked both metric-decision and metric-
injection tables. All 478 telemetry records were byte-for-byte equivalent by
SHA-256 before and after migration; the new tables were created, SQLite
integrity returned `ok`, and health, telemetry, 15-minute, and legacy injection
API checks returned HTTP 200. The source database was not changed.

The specific `phase11_1_prechange_copy.db` referenced in session notes was not
present at the stated session path. Therefore, migration compatibility was
verified on a CPU-era schema copy, not that exact named backup. The production,
historical, and existing accelerated-simulation database timestamps and sample
maxima were unchanged during the controlled simulation. The isolated
simulation database passed `PRAGMA integrity_check` and was removed after
verification. The temporary API server was stopped.

## Tests

- Focused injection, generator, storage, bucket analysis/scoring, detector,
  multi-metric, API, and simulation tests: **121 passed**.
- Final injection/storage recheck after stop-timestamp handling:
  **20 passed**.
- Full requested suite, `python -m pytest -q --ignore=data/backups`:
  **261 passed, 0 failed, 0 skipped**, with one existing
  pytest-asyncio deprecation warning about the unset default fixture loop scope.
- `node --check dashboard\dashboard.js`: passed.

The final focused validation command completed with **35 passed, 0 failed, 0
skipped**, and the same one warning. No failures were hidden or excluded.

## Limitations

- These results are synthetic and do not establish production accuracy.
- Short injections can be diluted by the 15-minute median and may remain
  NORMAL; duration-specific outcomes above are intentional and were not
  excluded.
- A final disposable UI run closed the earlier control-only limitation: Start
  queued and activated CPU HIGH at 95%, the worker persisted 8 tagged samples,
  the dashboard showed `Injection active`, and Stop returned `Injection
  stopped`. The dashboard displayed the injected 95% samples and the
  corresponding CPU anomaly event (score 14.93). This was separate from the
  six-direction accelerated matrix, whose complete-bucket outcomes remain in
  the JSON evidence.
- The exact session-noted pre-Phase-11 backup was unavailable; the fallback
  migration copy limitation is documented above.

## Final migration recheck and cleanup

The exact failure encountered during the final disposable-copy script was a
Windows `PermissionError [WinError 32]` while unlinking the copy before the
SQLite connection handle had been closed. Migration itself had already
completed successfully: 26,181 telemetry rows and their content hash matched
before and after, both additive tables existed, integrity was `ok`, and the
source database hash was unchanged. The named disposable copy was removed
after the process released the handle. No validation worker or API server
remained, and ports 8765 and 8766 were not listening.

No detector configuration or unrelated integration work was started.
