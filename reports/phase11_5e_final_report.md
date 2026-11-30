# Phase 11.5E Final Report

## Verdict

**IMPLEMENTED_WITH_LIMITATIONS**

The separate short-window signal and conservative gradual confirmation were
implemented and focused tests pass. The 98% recall target is **not claimed**:
the required independent holdout measurement of recall, precision, false
positive rate, and delay was not completed.

## Results

- Nine short-window tests pass, including CPU/RAM/TPS high and low supported
  cases, incomplete-data suppression, API exposure, and gradual confirmation.
- The full regression suite passed: 272 tests, one unrelated dependency
  deprecation warning, using `--ignore=data\backups`. Default discovery is
  blocked by duplicate test module names in the pre-existing
  `data\backups\phase11-prechange-20261104-1208` copy.
- Complete five-minute windows can emit `EARLY_WARNING`.
- Incomplete windows remain `INSUFFICIENT_DATA`.
- Two same-direction warnings are required for drift confirmation.
- Persistence is idempotent, preventing duplicate records for the same metric,
  window, origin, and scoring version.
- The original 15-minute detector remains available and its frozen settings
  are unchanged.

## Acceptance-criteria status

| Criterion | Status |
|---|---|
| Overall/per-metric recall | Not independently measured |
| Precision and normal-control FPR | Not independently measured |
| Detection delay | Not independently measured |
| Early-warning vs confirmed counts | Behavior tested; holdout counts pending |
| Baseline readiness and insufficient data | Tested |
| Duplicate alerts/records | Tested |
| API/dashboard consistency | Focused API/dashboard integration tested |
| 98% recall | Not achieved or demonstrated |

## Risks and next step

Five-minute windows improve delay and duration coverage but can be more
sensitive to ordinary market fluctuation, especially TPS. The new signal is
advisory and separate from the official 15-minute result. A fresh,
pre-registered holdout covering all metrics, directions, durations, sessions,
normal controls, reversals, and simultaneous incidents must be run before
production rollout or any threshold/floor calibration.

Threshold and scale-floor changes, drift signals that become actionable, and
any replacement of the frozen 15-minute result require company approval.

## Database and source safety

No production or historical database was modified. Validation used disposable
pytest databases. The implementation changes are limited to the files listed
in `phase11_5e_validation.json`.
