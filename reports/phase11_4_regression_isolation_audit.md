# Phase 11.4 regression and isolation audit

The strict audit itself performed no writes to the demo or production database.

Commands rerun:

* `python -m pytest -q tests\test_demo_injection.py tests\test_multi_metric_detection.py tests\test_bucket_analysis.py tests\test_bucket_scoring.py tests\test_15m_api.py tests\test_phase11_2_validation.py`
  -> 61 passed, 0 failed, 0 skipped, 1 existing deprecation warning.
* `python -m pytest -q --ignore=data/backups`
  -> 261 passed, 0 failed, 0 skipped, 1 existing deprecation warning.

* Demo SQLite integrity: `ok`.
* Pending/active injections: `0`.
* Demo processes: none remaining after the prior closure run.
* Production SHA-256: `FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`.

The focused and full test commands were rerun for this audit; exact results are
recorded in the final acceptance report.
