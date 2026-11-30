# Phase 11.5E Implementation

## Scope

Phase 11.5D identified incomplete five-minute incidents as the largest
demonstrated miss class. This implementation adds a separate five-minute
early-warning path while preserving the existing 15-minute detector.

## Changes

- Added `telemetry/short_window.py`.
  - Evaluates completed five-minute windows only.
  - Requires 90% coverage and seven uncontaminated, same-session historical
    windows.
  - Reuses the existing CPU, RAM, and TPS median/MAD thresholds and scale
    floors.
  - Excludes injected samples from historical baselines.
  - Emits `EARLY_WARNING`; it never changes a 15-minute decision.
  - Requires two consecutive same-direction warnings for drift confirmation.
  - Persists decisions idempotently.
- Added `short_window_decisions` persistence in `telemetry/storage.py`.
- Added worker scheduling in `telemetry/worker.py`, limited to the latest
  completed window during live or accelerated processing.
- Added the backward-compatible `/api/telemetry/early-warnings` endpoint and
  response models in `telemetry/api.py`.
- Added a separate dashboard section in `dashboard/index.html` and
  `dashboard/dashboard.js`.
- Added focused coverage in `tests/test_short_window.py`.

## Frozen behavior

The existing 15-minute aggregation, baseline selection, readiness rules,
metric thresholds, scale floors, and scoring formula were not changed. The
configured values remain CPU 6.0/1.0, RAM 6.0/1.0, and TPS 5.0/150.0
(threshold/scale floor).

No production or historical database was used or modified. Validation used
pytest temporary databases.

## Limitations

An independent 36-scenario old-versus-new holdout evaluation was not completed
in this phase. Therefore the 98% recall objective is not demonstrated and this
change should not be treated as production-approved calibration. Metric-specific
threshold or floor changes were deliberately not applied because the evidence
was insufficient to justify changing frozen sensitivity settings.
