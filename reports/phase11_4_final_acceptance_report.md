# Phase 11.4 final acceptance report

## Status: NOT ACCEPTED

Historical preparation and final-date readiness succeeded: all 25 slots have
three ready metric decisions with at least seven selected observations, and the
isolated database passes SQLite integrity. CPU HIGH/LOW, RAM HIGH/LOW, and TPS
HIGH/LOW have persisted database decisions. TPS and simultaneous scores
independently reconcile to the frozen formula, and API metric-decision fields
match the database.

The closure run also verified an in-session simultaneous CPU/RAM/TPS HIGH
injection. It persisted 900 samples for each metric and produced three
independent `HIGH_ANOMALY` decisions in bucket
`2026-10-27T05:15:00+00:00`. The API response contains the same metric-specific results. Saved browser
evidence supports the completed injection and anomaly labels, but a fresh
dashboard DOM/API capture is not recoverable after shutdown; dashboard
agreement is therefore only PROVISIONALLY VERIFIED. Evidence is in
`phase11_4_final_demo_evidence.json` and
`phase11_4_dashboard_simultaneous.png`.

Mandatory acceptance remains unmet:

* The dashboard offers six durations, but this closure run used the existing
  900-second duration; 30, 300, 450, 600, and 1800 seconds remain unverified.
* Historical replay batches samples directly into the disposable sample table
  for performance rather than invoking `process_sample` once per sample.
  Normal bucket aggregation, baseline, scoring, and decision persistence were
  used afterward. This fails the original requirement that historical samples
  pass through the normal worker persistence path.
* The analytics API accurately reports `partial` coverage for 7-, 15-, and
  30-day requests. The available reference data does not fill those windows;
  the dashboard does not present unavailable days as complete.

Focused tests (fresh strict-audit run): **61 passed, 0 failed, 0 skipped** in
39.26 seconds, one existing
`pytest-asyncio` deprecation warning. The full suite was started after the
focused run and completed with **261 passed, 0 failed, 0 skipped** in 160.02
seconds, with the same one warning.

The isolated API health endpoint returned `status=ok` and
`mode=ACCELERATED SIMULATION`. The dashboard screenshot is
`phase11_4_dashboard_current.png`. Production data was not targeted; final
shutdown completed. The temporary API and worker processes are stopped, the
demo database has zero pending injections, and all nine injection records are
`completed`. SQLite integrity returned `ok`. The production SHA-256 before and
after is
`FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`.

The final closure evidence is
`phase11_4_final_demo_evidence.json`; the simultaneous dashboard screenshot is
`phase11_4_dashboard_simultaneous.png`.

Frozen CPU/RAM/TPS thresholds, floors, median/MAD scoring, session boundaries,
eligibility, readiness, and 15-minute aggregation were unchanged. See
`phase11_4_analytics_validation.md` and
`phase11_4_replay_pipeline_audit.md` for the strict audit.
