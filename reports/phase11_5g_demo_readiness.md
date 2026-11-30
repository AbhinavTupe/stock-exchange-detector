# Phase 11.5G Demo Readiness Audit

## Verdict

**DEMO_READY_WITH_LIMITATIONS**

The correctness fixes and the documented regression suite are passing, and a disposable
telemetry-to-API-to-dashboard smoke path works. The demonstration is suitable with the
limitations below. This is not an independent reliability validation and does not
demonstrate 98% recall.

## Scope and source inspection

Inspected:

- `telemetry/short_window.py`
- `telemetry/bucket_analysis.py`
- `telemetry/bucket_scoring.py`
- `telemetry/worker.py`
- `telemetry/storage.py`
- `telemetry/api.py`
- `telemetry/generator.py`
- `dashboard/index.html`
- `dashboard/dashboard.js`
- `tests/test_short_window.py`
- `tests/test_anomaly_15m.py`
- `tests/test_demo_injection.py`
- `reports/phase11_5g_correctness_fixes.md`
- `reports/phase11_5g_correctness_validation.json`

The workspace is not a Git repository, so a repository diff against the frozen original
was unavailable. Current source inspection and regression tests were used instead. The
only source edit during this audit was a stale internal type annotation in
`telemetry/short_window.py`; detector behaviour was unchanged.

## Correctness verification

- Sustained evidence uses sorted, unique epoch-second timestamps.
- A run advances only when the next timestamp is exactly one second later.
- Missing timestamps, duplicate timestamps, and normal values break evidence.
- Out-of-order samples are sorted before evaluating continuity.
- HIGH and LOW use the same continuity implementation.
- Target readiness counts valid observations separately for CPU, RAM, and TPS.
- Missing, invalid, and out-of-range values do not qualify metric coverage.
- The minimum is 90% of the five-minute target window (270 valid seconds).
- Early warnings remain separate from confirmed 15-minute anomalies.

## Frozen 15-minute detector

Current configuration remains:

| Metric | Threshold | Scale floor |
|---|---:|---:|
| CPU | 6.0 | 1.0 |
| RAM | 6.0 | 1.0 |
| TPS | 5.0 | 150.0 |

The current source still uses the existing 15-minute bucket aggregation, 90% readiness,
same-session/exact-slot historical baselines, seven comparable buckets, median/MAD
scoring, contamination exclusion, and existing eligibility rules. No original detector
threshold, formula, baseline, aggregation, or eligibility code was changed.

## Focused demo scenarios

| Scenario | Result | Evidence |
|---|---|---|
| Opening, active, closing, and session-boundary classification | PASS | Existing bucket-analysis, detector, and transition regression tests |
| Normal workload and transition handling | PASS | Full suite and detector evaluation regression tests |
| CPU/RAM/TPS HIGH and LOW short-window paths | PASS | 21 short-window tests and direction coverage |
| Exactly 60 consecutive seconds | PASS | Focused continuity regression |
| 59 seconds | PASS | Focused continuity regression |
| Gaps, duplicates, out-of-order samples, normal interruption | PASS | Focused continuity regression |
| Metric-specific incomplete coverage | PASS | Focused coverage regression |
| Confirmed 15-minute behaviour remains distinct | PASS | 15-minute detector/anomaly tests |
| API persistence and duplicate-control paths | PASS | API, persistence, and injection tests |

## Disposable end-to-end smoke test

Using a fresh SQLite database, the official generator and `worker.process_sample`:

- `/api/health`: HTTP 200, `status=ok`.
- `/api/telemetry?limit=1`: HTTP 200, one persisted sample.
- `/api/anomaly-events?limit=1`: HTTP 200, zero events for the normal sample.
- `/dashboard/`: HTTP 200 and dashboard heading present.
- `/dashboard/dashboard.js`: HTTP 200, 36,103 bytes; `node --check` passed.
- Metric injection start: HTTP 202, `pending`.
- Metric injection status: HTTP 200, `pending`.
- Metric injection stop: HTTP 200, `stopped`.
- Disposable database persisted one injection row and one telemetry row.

The API injection control correctly rejected a non-local client in a separate smoke
attempt (HTTP 403), as required by the existing safety control.

## Regression results

- Focused short-window tests: **21 passed, 1 warning**.
- Detector/API/injection regression selection: **60 passed, 1 warning**.
- Full documented suite (`--ignore=data\backups`): **284 passed, 1 warning**.
- Warning: existing `StarletteDeprecationWarning` for Starlette's `TestClient` with
  `httpx`; it originates in the installed dependency and was not introduced by this
  audit.
- No test failures.

## Database safety

All smoke checks used disposable temporary SQLite databases. No production or historical
database was opened for writing. The temporary-directory cleanup occasionally reported
the known Windows SQLite file-lock `PermissionError` after the process completed; this
affected cleanup only, not repository or application data.

## Limitations

- No live browser session was used; dashboard delivery and JavaScript syntax were
  verified through the API/static-resource smoke path.
- No broad independent holdout, threshold tuning, or recall measurement was performed.
- The previous independent validation remains limited to the reported 80% combined
  recall before the later continuity/coverage fixes; 98% recall is not claimed.
- A full live worker process with wall-clock dashboard polling was not required for
  this correctness audit; the worker function, persistence, API, and injection paths
  are covered by existing tests and the disposable smoke path.

## Final distinction

The implementation is regression-stable and demonstrable with the controlled injection
workflow, subject to the limitations above. Demo readiness is therefore
`DEMO_READY_WITH_LIMITATIONS`; independent reliability validation remains incomplete.
