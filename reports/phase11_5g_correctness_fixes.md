# Phase 11.5G Correctness Fixes

## Verdict

**CORRECTNESS FIXES IMPLEMENTED AND VALIDATED**

Detector reliability is not re-rated in this task. The 98% recall target is
not claimed, and the broader independent holdout was intentionally not run.

## Defect 1: sustained evidence did not enforce timestamp continuity

### Root cause

`_read_values()` previously returned only metric values. The sustained-extreme
helper counted adjacent list entries, so missing timestamps, duplicate
timestamps, or invalid samples removed before scoring could make non-contiguous
samples appear to be a continuous one-minute run.

### Correction

- `_read_values()` now preserves `(epoch_second, metric_value)` pairs.
- `_has_sustained_extreme()` sorts input timestamps, ignores duplicate
  timestamps for run length, and resets the run whenever timestamps are not
  exactly one second apart.
- HIGH and LOW evidence use the same continuity logic.
- Out-of-order input is handled deterministically.

The existing threshold boundary and 60-second requirement are unchanged.

## Defect 2: target coverage was not metric-specific

### Root cause

Target readiness used total timestamp coverage and only checked that the
metric had at least one value. A metric with one valid observation could
therefore reach scoring/peak evaluation if other metrics supplied the window's
timestamps.

### Correction

- Valid metric observations now define that metric's coverage.
- Each metric independently requires the existing 90% minimum
  (`270` valid one-second observations in a five-minute window).
- Missing, invalid, and duplicate metric observations cannot inflate coverage.
- Historical baseline coverage remains based on valid metric observations and
  the existing contamination/readiness rules.

## Tests added

`tests/test_short_window.py` now covers:

- Exactly 60 consecutive HIGH and LOW seconds.
- 59 consecutive seconds.
- Extreme values spread across 90 seconds.
- Missing timestamps.
- Duplicate timestamps.
- Out-of-order timestamps.
- Normal-value interruptions.
- Independent CPU/RAM/TPS target coverage.
- Exact minimum coverage.
- Missing/invalid values not qualifying a target.

## Validation

- Focused short-window suite: **21 passed**, 1 existing dependency warning.
- Detector and integration regression suite: **110 passed**, 1 warning.
- Full suite: **284 passed**, 1 warning, using `--ignore=data\backups`.
- Pylance syntax checks: no errors.
- VS Code Problems checks: no errors in modified files.

The warning is the existing Starlette/httpx deprecation warning.

## Frozen behavior and safety

The original 15-minute detector code, thresholds, scoring formula,
aggregation, baseline selection, and anomaly eligibility were not modified.
Early warnings remain separate from confirmed 15-minute anomalies.

No production or historical database was modified. Tests used disposable
temporary databases only.

## Remaining limitations

This task validates implementation correctness only. It does not measure
recall, precision, false-positive rate, detection delay, or Wilson confidence
intervals on a new broad holdout. The 98% recall target remains
undemonstrated.
