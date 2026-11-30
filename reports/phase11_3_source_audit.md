# Phase 11.3 — Source Audit (Before Implementation)

**Audit date:** 2026-11-04  
**Scope:** read-only inspection. No application source files were changed to
produce this audit.

## Existing injection mechanism

- The dashboard currently offers a local-only, bounded **CPU increase** control.
  It sends `duration_seconds` and `cpu_deviation_pct` to
  `POST /api/demo/injection`; a delete request stops it. The API also supports
  status reads. Localhost and same-origin checks protect the control endpoints.
- `start_demo_injection` writes a single-row `demo_injection_state` record with
  UUID, pending/active/completed/stopped/expired state, request/expiry/start/
  stop timestamps, CPU deviation, requested duration, sample count, and first/
  last sample timestamps. Its original column constraints limit duration to
  5–30 seconds and CPU increase to 5–30 percentage points. Additive columns
  record simulated duration and first sample time.
- On each worker iteration, `poll_demo_injection` activates the pending request.
  The worker calls the existing `generate_sample`, adds the CPU deviation, tags
  context with `anomaly_injected` and `demo_injection_id`, persists through
  `process_sample`, and records successful injected samples. CPU is capped at
  100 by the worker; RAM/TPS are unchanged. The generator's own CPU anomaly
  option sets an absolute CPU value and is separate from dashboard injection.
- The legacy control has no configurable start timestamp, low direction,
  RAM/TPS effects, simultaneous effects, per-metric execution counts, or
  execution-error field. Its TTL is wall-clock based, while duration is
  simulated-sample based; this is not a suitable clock contract for scheduled
  accelerated-simulation events.

## Pipeline, metadata, and historical learning

- Existing CPU injection samples travel through the worker's normal generation,
  per-sample diagnostic detector, sample persistence, and worker scheduler.
- Workload context records the injection marker and ID. `aggregate_15m_bucket`
  counts marked samples, marks the bucket contaminated, and stores the count.
- Historical selection in `build_historical_metric_baseline` excludes
  historical buckets with injected samples, as well as incomplete,
  structurally invalid, duplicate, anomalous, and ineligible buckets. The
  target injected bucket can still be scored; its contamination prevents it
  from becoming future history.
- Buckets are only processed at/after their end. Coverage must meet 90% and
  metric-valid samples are required for an eligible baseline target. With
  fewer than seven comparable buckets, readiness is reported instead of a
  metric anomaly decision.

## API and dashboard surfaces

- `/api/demo/injection` exposes the legacy CPU-only state and commands.
  `DemoInjectionResponse` returns its timestamps, requested duration, CPU
  deviation, injected sample count, and first/last sample time.
- The existing dashboard injection card is wired to that endpoint and reports
  the CPU increase and sample range. It has no metric, direction, or start-time
  selector.
- The 15-minute API returns independent metric decisions and bucket
  timestamps; the dashboard renders each metric's value/status/direction,
  score/threshold, readiness, baseline, and bucket end.

## Phase 11.2 context

The Phase 11.2 configuration freeze remains in force: CPU 6.0 / 1.0 percentage
point, RAM 6.0 / 1.0 percentage point, and TPS 5.0 / 150 TPS; same-session,
same-slot baselines; 7/14/28-day lookback; seven required eligible buckets.
Phase 11.2 also found that the old evaluator's 900-second delay was a hard-coded
bucket interval, and that sub-15-minute events can leave a bucket median
unchanged. No conclusions here change that scoring or evaluation evidence.

## Gap and minimal implementation boundary

The current UI/API/storage path cannot validate the requested CPU/RAM/TPS
HIGH/LOW and simultaneous injections across 30–1,800 seconds or scheduled
onsets. The implementation that follows adds an additive, isolated
multi-metric injection record/API while retaining the legacy CPU endpoint and
payload. The worker will still use the existing generator and sample/bucket
pipeline. Requested absolute metric targets will be range-validated, never
silently clamped. Detector/scoring/baseline configuration and official
15-minute aggregation are out of scope.

## Files inspected

- `telemetry/generator.py`, `telemetry/worker.py`,
  `telemetry/bucket_analysis.py`, `telemetry/bucket_scoring.py`,
  `telemetry/storage.py`, and `telemetry/api.py`
- `dashboard/index.html`, `dashboard/dashboard.js`
- `tests/test_demo_injection.py`, `tests/test_generator.py`,
  `tests/test_anomaly_15m.py`, `tests/test_bucket_analysis.py`,
  `tests/test_multi_metric_detection.py`
- `reports/phase11_2_detection_delay_audit.md`,
  `reports/phase11_2_configuration_freeze.md`, and
  `reports/phase11_2_validation_report.md`

## Closure verification

The implementation was subsequently exercised through the isolated accelerated
worker and the dashboard/API evidence listed in the Phase 11.3 validation
reports. The frozen detector configuration remains unchanged. Focused
validation completed with 35 passed tests; the final full suite completed with
261 passed tests and one pre-existing pytest-asyncio deprecation warning.
