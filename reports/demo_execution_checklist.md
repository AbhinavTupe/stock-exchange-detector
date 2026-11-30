# Demo Execution Checklist

## Before launch

- [ ] Use a disposable demo database, not `data/telemetry.db`,
      `data/historical_synthetic_7d.db`, or `data/simulation_60x.db`.
- [ ] Confirm Python 3.11+ and project dependencies are installed.
- [ ] Set the same `DATABASE_PATH` in the worker and API terminals.
- [ ] Start the worker first; verify it logs `REAL-TIME` and emits CPU, RAM,
      and TPS sample records.
- [ ] Start FastAPI on `127.0.0.1:8000`.
- [ ] Open <http://127.0.0.1:8000/dashboard/>.

## Live data and integration

- [ ] `GET /api/health` reports `status: ok`.
- [ ] `GET /api/telemetry?limit=1` returns the newest persisted sample.
- [ ] Wait several seconds; verify timestamps advance and CPU, RAM, and TPS
      values are populated.
- [ ] Verify `GET /api/telemetry/15m`, `/api/anomaly-events`, and
      `/api/telemetry/early-warnings` return successfully.
- [ ] Verify the dashboard shows fresh telemetry and no API or analysis error.
- [ ] Optional restart check: stop only the worker, restart it against the same
      disposable database, and confirm new timestamps continue.

## Official 15-minute anomaly demonstration

- [ ] Select an active session/exact slot with a `BASELINE_READY` baseline and
      seven valid comparable historical buckets.
- [ ] In the dashboard choose CPU, `HIGH`, target `95`, duration `900` seconds,
      and no scheduled start.
- [ ] Click **Start Injection** in the dashboard.
- [ ] Confirm injection completion, 900 affected samples, and the first/last
      sample timestamps.
- [ ] Wait until the affected 15-minute target bucket is complete.
- [ ] Verify the API decision and dashboard card; check metric, direction,
      score, threshold, readiness, and session/slot.
- [ ] Do not accept a one-minute injection as proof of a confirmed 15-minute
      anomaly. If the bucket is `INSUFFICIENT_DATA`, stop and establish a valid
      baseline rather than changing detector rules.

## Verified reference run

The executed browser test used CPU HIGH at 95% for 900 simulated seconds on a
disposable accelerated database. It produced 900/900 injected samples and
100.0% coverage in the 12:45–13:00 IST bucket. The official CPU result was
`HIGH_ANOMALY`, score 47.345 versus threshold 6.0, with seven selected baseline
buckets and `BASELINE_READY`; RAM and TPS were `NORMAL`. The filtered dashboard
rendered that CPU result. This validates the tested path, not production
reliability or detector recall.

## Shutdown

- [ ] Stop worker and API with **Ctrl+C**.
- [ ] Confirm the API port is no longer listening.
- [ ] Keep or remove only the explicitly chosen disposable demo database after
      all processes have stopped; do not remove project or historical data.

