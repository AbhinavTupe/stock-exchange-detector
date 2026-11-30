# Phase 11.3 ? End-to-End Validation

## Pipeline exercised
Generated historical fixture samples -> worker `generate_sample` -> scheduled metric injection -> worker tagging and persistence -> completed 15-minute aggregation -> same-slot baseline/scoring -> SQLite decision rows -> FastAPI `/api/telemetry/15m`.

- Seven trading-day history was generated for seven exact slots (49 complete buckets; 44,100 samples). 49 eligible historical buckets were confirmed.
- Actual worker injected 10,380 samples across 13 injection records; each requested duration matched the recorded sample count.
- Total telemetry rows: 57,600; 15-minute bucket rows: 207; target-day metric-decision rows: 96; SQLite integrity: `ok`.
- 15-minute API: HTTP 200; 207 completed analysis responses. Active/pending injections at end: 0.
- Existing live/historical database fingerprints unchanged: True.

## Per-case outcomes
| Case | Duration requested/actual (s) | Samples | Decision statuses in affected buckets |
|---|---:|---:|---|
| duration_30_cpu_high | 30/30 | 30 | CPU=NORMAL; RAM=NORMAL; TPS=NORMAL |
| duration_300_cpu_low | 300/300 | 300 | CPU=NORMAL; RAM=NORMAL; TPS=NORMAL |
| duration_450_ram_high | 450/450 | 450 | CPU=NORMAL; RAM=HIGH_ANOMALY; TPS=NORMAL |
| duration_600_ram_low | 600/600 | 600 | CPU=NORMAL; RAM=LOW_ANOMALY; TPS=NORMAL |
| duration_900_tps_high | 900/900 | 900 | CPU=NORMAL; RAM=NORMAL; TPS=HIGH_ANOMALY |
| duration_1800_tps_low | 1800/1800 | 1800 | CPU=NORMAL; RAM=NORMAL; TPS=LOW_ANOMALY; CPU=NORMAL; RAM=NORMAL; TPS=LOW_ANOMALY |
| cpu_high_full_bucket | 900/900 | 900 | CPU=HIGH_ANOMALY; RAM=NORMAL; TPS=NORMAL |
| cpu_low_full_bucket | 900/900 | 900 | CPU=LOW_ANOMALY; RAM=NORMAL; TPS=NORMAL |
| ram_high_full_bucket | 900/900 | 900 | CPU=NORMAL; RAM=HIGH_ANOMALY; TPS=NORMAL |
| ram_low_full_bucket | 900/900 | 900 | CPU=NORMAL; RAM=LOW_ANOMALY; TPS=NORMAL |
| tps_high_full_bucket | 900/900 | 900 | CPU=NORMAL; RAM=NORMAL; TPS=HIGH_ANOMALY |
| tps_low_full_bucket | 900/900 | 900 | CPU=NORMAL; RAM=NORMAL; TPS=LOW_ANOMALY |
| simultaneous_high_full_bucket | 900/900 | 900 | CPU=HIGH_ANOMALY; RAM=HIGH_ANOMALY; TPS=HIGH_ANOMALY |

## Interpretation and limitations
- Injected samples are labelled in workload context; bucket summaries count them as contamination, and historical baseline selection excludes their buckets. Target buckets are still scored when otherwise eligible.
- Short-event medians and misses are measured, not forced. See the JSON matrix for baseline median/MAD, scale, directional scores, thresholds, decisions, and API responses.
- Historical samples were generated with the existing telemetry generator as isolated baseline fixtures. All target samples went through `run_worker`; they were not directly inserted.
- The API response statuses correspond to the persisted metric decision rows. The browser dashboard is verified separately with screenshots.
- This synthetic validation does not establish production accuracy.

## Migration compatibility

An isolated copy of the CPU-era `data/telemetry.db` schema lacked both
`metric_demo_injections` and `metric_bucket_decisions_15m`. `initialize_database`
created the additive tables; all 478 telemetry rows retained the same SHA-256
digest, `PRAGMA integrity_check` returned `ok`, and the health, telemetry,
15-minute, and legacy injection APIs returned HTTP 200. The source database was
not modified. The session-noted `phase11_1_prechange_copy.db` was unavailable,
so this was a compatible CPU-era schema copy rather than that exact backup.

## Browser evidence

Actual persisted worker decisions were rendered in these dashboard screenshots:

- [CPU HIGH](./phase11_3_cpu_high.png)
- [CPU LOW](./phase11_3_cpu_low.png)
- [RAM HIGH](./phase11_3_ram_high.png)
- [RAM LOW](./phase11_3_ram_low.png)
- [TPS HIGH](./phase11_3_tps_high.png)
- [TPS LOW](./phase11_3_tps_low.png)
- [Simultaneous multi-metric HIGH](./phase11_3_simultaneous_multi_metric.png)

## Final closure checks

- Focused validation: **35 passed, 0 failed, 0 skipped, 1 warning**. The
  warning is the existing pytest-asyncio deprecation warning for an unset
  default fixture loop scope.
- Full suite: **261 passed, 0 failed, 0 skipped, 1 warning**.
- The dashboard/API control test accepted a valid queued request, exposed its
  metric, direction, duration, and status, stopped it successfully, and the
  API test rejected an out-of-range target with HTTP 422 rather than clamping
  it. The control-only browser probe had zero samples because no worker was
  running at that moment; worker execution and detector persistence were
  separately verified in the isolated end-to-end run.
- A disposable copy of `data/simulation_60x.db` preserved all 26,181 telemetry
  rows and the content hash, created both additive tables, returned `ok` from
  `PRAGMA integrity_check`, and left the source hash unchanged. The first
  rerun script reported a Windows file-lock cleanup error because its SQLite
  handle was still open; this was a test-harness cleanup issue, not a
  migration failure. The specifically named disposable file was removed after
  the handle closed.
- No pending injections, validation workers, or API listeners on ports
  8765/8766 remain. Protected database timestamps were unchanged after
  validation.

## Final dashboard control run

To close the UI-to-worker gap, a separate disposable database and API server
on port 8767 were used. The dashboard Start control queued and activated a CPU
HIGH request at 95% for 900 simulated seconds. While active, the dashboard
showed `Injection active` and the worker persisted tagged samples; Stop then
returned `Injection stopped` with 8 persisted injected samples. The recent
telemetry table showed the 95% values with `DEMO INJECTED`, and the dashboard
event view showed the corresponding CPU 95.00% anomaly event with score 14.93.
The server, worker, and disposable database were removed after verification.
