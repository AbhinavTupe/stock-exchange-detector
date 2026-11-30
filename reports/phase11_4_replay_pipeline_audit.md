# Phase 11.4 replay pipeline audit

## Result: FAILED against the original replay-path requirement

`telemetry/demo_replay.py` calls `generate_sample` for each simulated second,
but batches those samples with direct `sqlite3.Connection.executemany` calls
into `telemetry_samples`. It does not call `worker.process_sample`,
`storage.save_sample_and_detection`, or the worker’s injection/persistence
callbacks for historical rows.

After the direct sample writes, it calls
`process_completed_bucket_windows`. That production bucket finalizer performs
the normal 15-minute aggregation, historical eligibility filtering, baseline
calculation, metric scoring, and decision persistence. The utility does not
directly insert completed buckets, baselines, or detector decisions.

The implementation therefore has two distinct facts:

* **Bucket/finalizer path:** VERIFIED as the normal implementation.
* **Historical sample-through-worker requirement:** FAILED; sample persistence
  was bypassed for performance.

This audit makes no source or database changes and does not regenerate the
dataset. The bypass is documented rather than silently corrected.
