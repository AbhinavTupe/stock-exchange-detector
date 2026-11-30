# Phase 11.5F Implementation Notes

## Code change

Updated `telemetry/short_window.py` to add a conservative sustained-extreme
companion signal. A five-minute window must still be complete and baseline-ready.
The companion signal requires at least 60 consecutive valid samples at or beyond
the existing metric-specific threshold boundary. It then emits the same
advisory `EARLY_WARNING` status with an explicit explanation.

The existing median/MAD score, thresholds, scale floors, session-specific
baseline selection, injected-sample exclusion, 15-minute detector, API, and
dashboard contracts remain intact.

## Test change

Added a focused one-minute sustained CPU extreme test to
`tests/test_short_window.py`. Existing direction, incomplete-data, gradual,
API, persistence, and regression coverage remains passing.

## Approval boundary

This is an observable detector-behavior change and requires company approval
before production activation. No frozen threshold or scale-floor change was
made.
