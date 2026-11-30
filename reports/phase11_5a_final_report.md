# Phase 11.5A final report

## Status: ACCEPTED

Historical replay samples pass through the existing worker processing path.
There is no direct replay insertion of completed buckets, baselines, or
detector decisions. The corrected implementation and runtime summary path are
covered by [`tests/test_demo_replay.py`](../tests/test_demo_replay.py).

## Reproducible validation

Validation used the retained disposable copy
`C:\Users\abhin\AppData\Local\Temp\phase11_5a_final_validation.db`.

* Operations: 2-call overlap, then 86,400-call full-day replay.
* Processed calls: 86,402.
* Samples added: 2 + 86,398 = **86,400**.
* Duplicate timestamps skipped: **2**, all expected overlaps.
* Finalizer return: **37**.
* New buckets: **12** on `2026-10-27` and **25** on `2026-10-28`.
* Replay-date decisions: **75** (25 slots × CPU/RAM/TPS).
* Replay-date readiness: all 75 `BASELINE_READY`, each with selected count >= 7.
* SQLite integrity: **ok**.
* Detector configuration: unchanged value-for-value.

## Regression commands

Focused:
`python -m pytest -q tests\test_demo_replay.py tests\test_demo_injection.py tests\test_multi_metric_detection.py tests\test_bucket_analysis.py tests\test_bucket_scoring.py tests\test_15m_api.py tests\test_phase11_2_validation.py`
-> **63 passed, 0 failed, 0 skipped**.

Full:
`python -m pytest -q --ignore=data/backups`
-> **263 passed, 0 failed, 0 skipped** in 211.66 seconds.

The only warning is the existing pytest-asyncio deprecation warning about
unset fixture loop scope.

## Database isolation

Original Phase 11.4 demo SHA-256, unchanged:
`1823AD36884CE8D3703AB3F6695D61EC34672FA9F3BD8789495F5017F336A158`.

Production SHA-256, unchanged:
`FC98C8ABEA19B247C76569E7F9B4B20B6737063327D5C97E8D1F88F31BFE79BB`.

No demo process remains. This phase validates replay pipeline compliance and
does not begin injection-duration validation or modify frozen detector logic.
