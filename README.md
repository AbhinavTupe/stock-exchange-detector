# Ariviti Stock Exchange Infrastructure Anomaly Detection PoC

> **Experimental demo only.** The generator emits synthetic data labeled
> `NSE_SIM`; the project is not connected to NSE or another live exchange.

## One-page overview

**Problem.** Demonstrate collection, persistence, experimental anomaly scoring,
and visualization for CPU, RAM, and transaction-throughput telemetry without
claiming production accuracy.

**Architecture.** The generator runs inside the worker. SQLite is the default
store; Phase 11.18 decisions also use a SQLite sidecar. FastAPI serves the
dashboard. Optional PostgreSQL paths support API reads, asynchronous mirroring,
and an opt-in PostgreSQL-first write mode with a SQLite outbox fallback.

```mermaid
flowchart LR
    G["Synthetic generator"] --> W["telemetry.worker"]
    W --> S[("SQLite — default / local fallback")]
    W --> D["Phase 11.18 experimental detector"]
    D --> S2[("SQLite decision sidecar")]
    S --> A["FastAPI"]
    S2 --> A
    A --> UI["Dashboard"]
    S -. "optional async mirror / write-through" .-> P[("PostgreSQL")]
    P -. "optional supported API reads / cutover" .-> A
```

**Run locally (Windows PowerShell, from the repository root).** With project
dependencies installed, use the existing presentation launcher:

```powershell
.\start_demo.ps1
```

It creates a new timestamped SQLite database, starts the worker and API, checks
readiness, and opens the dashboard at `http://127.0.0.1:8007/dashboard/`.
The script and its expected readiness checks are documented in the
[Phase 11.20 demo runbook](reports/phase11_20_demo_runbook.md). The launcher
was verified on 2026-12-03 with a fresh timestamped database. Its simulated
date is fixed at 2026-11-06; if a custom `MARKET_CALENDAR_PATH` does not cover
that date, clear the variable for the PowerShell session to use the built-in
calendar. See [the demo script](docs/DEMO_SCRIPT.md) for the full verification
and PostgreSQL isolation steps. For setup alternatives, use the existing
[demo startup guide](reports/demo_startup_guide.md).

**Results (not production evidence).**

| Evaluation | Result | Source |
|---|---|---|
| Synthetic scenarios | Current configuration detected 21/60 events; scenario-selected configuration detected 35/60. Both had zero false-alarm episodes in this synthetic evaluation. | [Phase 11.18 scenario evaluation](reports/phase11_18_scenario_evaluation_20261201.md) |
| NAB CPU series | Current defaults: 0.574 false-alarm episodes/hour; scenario-selected: 0.639. Both detected 8/13 labeled windows. This is a descriptive CPU-only check, not NSE data. | [Phase 11.18 real-data evaluation](reports/phase11_18_real_data_eval_20261203.md) |
| False-alarm reduction study | Negative result: selected C5 did not meet the pre-registered false-alarm-minutes reduction criterion and regressed on synthetic misses and delay, despite fewer held-out false-alarm episodes/hour. | [Held-out study](reports/false_alarm_reduction_held_out_20261203.md) |

**PostgreSQL defaults and opt-ins.**

| Setting | Default | Meaning |
|---|---|---|
| `TELEMETRY_READ_BACKEND` | `sqlite` | Reads use SQLite unless explicitly switched; PostgreSQL reads cover only supported API routes. |
| `TELEMETRY_WRITE_MIRROR` | `off` | Optional asynchronous SQLite-to-PostgreSQL mirror. |
| `TELEMETRY_WRITE_BACKEND` | `sqlite` | `postgres` keeps legacy SQLite-first asynchronous write-through; `postgres-primary` commits PostgreSQL first, then SQLite, with a durable SQLite outbox fallback. |

For prerequisites, commands, rollback, and limitations, see
[PostgreSQL cutover](docs/POSTGRESQL_CUTOVER.md) and
[PostgreSQL Stage 1 copy](docs/POSTGRESQL_STAGE1_COPY.md). Do not use credentials
in command history or commit them.

## Further technical detail

For the detailed detector protocol and synthetic holdout, see the
[Phase 11.18 final evaluation](reports/phase11_18_final_evaluation.md), the
[scenario evaluation](reports/phase11_18_scenario_evaluation_20261201.md),
and [real-data evaluation](reports/phase11_18_real_data_eval_20261203.md).

### Phase 11.18 time-aware comparison (experimental, off by default)

The versioned [Phase 11.18 config](telemetry/phase11_18_config_v1.json)
freezes the existing one-second sampling, 900-second bucket, 60-second window,
15-second cadence, 3.5 evaluation / 4.0 live score thresholds, 2.5
per-sample threshold, 10-second persistence, seven-reference count, CPU/RAM
scale floors of 1.0, TPS floor of 150.0, clean-reference filters, and
`2026-11-06` baseline cutoff. The evaluation/live cutoff override remains
available. Config loading rejects schema and value errors.

Two live switches are independent and default to `false`:

```powershell
$env:PHASE11_18_WEEKDAY_MATCHING = "true"
$env:PHASE11_18_WORKLOAD_ADJUSTMENT = "true"
```

Set either variable to `"false"` to use only the other mode. Weekday matching
uses the seven latest clean references for the same session, 15-minute slot,
and weekday, strictly before the evaluated local date and cutoff. If fewer
than seven exist it explicitly falls back to clean same-session/slot history,
also strictly past-only; fewer than seven after fallback yields
`INSUFFICIENT_DATA`. Workload adjustment uses only contiguous, finite samples
from the previous 300 seconds in the same slot. It excludes invalid samples
and per-sample residuals above 2.5 robust deviations, requires 80% clean
history, has a half-scale cap and development-selected gain of 0.25, and
freezes when recent history is suspect; it does not change the score
threshold. It uses observed metric residuals as a workload proxy (not a
forecast). Injection labels are not used to score decisions; evaluation labels
are used only for evaluation and reference-history hygiene. A separate
sidecar migration adds mode,
effective config version, selected reference dates, fallback, expected values,
and explanation without altering existing decision rows.

The expanded synthetic evaluator uses 70 past-only weekday reference days
(January 6-April 11, 2025), 10 chronological development weekdays (April
14-25, 2025), and a separately generated later test split. Each date contains
opening (09:15, 09:30), active trading (10:00, 12:00), and closing (14:30,
14:45) session/slot buckets. The deterministic daily load factor is
`1 + 0.11*sin(1.71*i) + 0.07*cos(0.43*i) + 0.018*(weekday_index-2)`; values
also vary within a 15-minute bucket. A normal workload transition at second
300 adds 0.5 CPU points, 0.4 RAM points, and 80 TPS. Scenarios cover CPU/RAM/TPS
HIGH and LOW, short spikes, sustained shifts, slow drift, normal peaks,
legitimate workload transitions, and gaps. Four contaminated reference
buckets are excluded. These are explicit synthetic assumptions, not real
market data.

The development-only gain candidates are 0.25, 0.5, and 1.0, selected by
combined F1, then fewer false-positive windows, then smaller gain. The
development split contains all three sessions, all six session/slot pairs,
two dates for each weekday, and repeated instances of every scenario. The
score threshold remains 4.0. The simulator's injection labels are used only
for evaluation truth and contaminated-reference hygiene; they are not passed
to the detector or workload adjustment.

Evaluation units are one metric-by-60-second-window decision at a 15-second
stride; a window is positive with at least 5 seconds of injection overlap.
Alert episodes group fired decisions per metric and bucket while successive
window starts are at most 60 seconds apart. False alarms/hour is false alert
episodes divided by valid, scorable one-second metric observations / 3600.
Detection delay is the first positive-overlap fired decision's end time minus
the injected event start. `INSUFFICIENT_DATA` decisions are counted separately
and excluded from TP/FP/FN. Both adaptive live switches remain off unless
independent, representative data demonstrates a repeatable benefit.

To reproduce the development-only tuning/trace, run
`tune_development()` from `telemetry.phase11_18_adaptive_evaluation`. A
holdout should be generated only after freezing the code, config, gain, and
evaluation rules. `generate_later_test_set()` rejects dates overlapping the
development split, and `evaluate_frozen_test()` evaluates current,
weekday-only, workload-only, and combined modes on the identical samples;
the CSV writer refuses to overwrite an existing output. Keep new results in a
new file under `reports\` and do not replace any frozen report or database.

The application currently persists telemetry and decisions in SQLite.
Application-level forecasting remains pending. The Phase 11.21 validation
report identified a pre-existing typo in the selected-configuration SHA-256
printed in the Phase 11.19 and 11.20 reports; those frozen reports are
intentionally left unchanged.

An optional asynchronous write mirror can be enabled with
`TELEMETRY_WRITE_MIRROR=postgres`; it defaults to `off`. SQLite remains
the committed source in that mode. `TELEMETRY_WRITE_BACKEND=postgres` is the
legacy asynchronous SQLite-first mode. The opt-in
`TELEMETRY_WRITE_BACKEND=postgres-primary` commits a transaction to PostgreSQL
before SQLite and records PostgreSQL outages in a durable SQLite outbox. It
does not provide an atomic transaction across both databases; see the
[primary-mode design and failure matrix](docs/POSTGRESQL_PRIMARY_SYNC_DESIGN.md).
Reads continue to use SQLite unless `TELEMETRY_READ_BACKEND` is changed. To
repair missed changes, set `TELEMETRY_POSTGRES_DSN` and
`TELEMETRY_POSTGRES_SCHEMA`, then run:

```powershell
.\.venv\Scripts\python.exe -m telemetry.postgres_backfill --source .\data\telemetry.db --schema $env:TELEMETRY_POSTGRES_SCHEMA
.\.venv\Scripts\python.exe -m telemetry.postgres_verify --source .\data\telemetry.db --schema $env:TELEMETRY_POSTGRES_SCHEMA
```

Backfill upserts the current SQLite snapshot and resets PostgreSQL identity
sequences. The experimental-shadow and Phase 11.18 live sidecar databases are
not mirrored.

See [docs/POSTGRESQL_CUTOVER.md](docs/POSTGRESQL_CUTOVER.md) for readiness,
enable, restart-based rollback, outbox handling, and cutover limitations.

## Windows PowerShell setup

Run these commands from the project directory:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

If PowerShell blocks activation, allow it for the current terminal and retry:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

Python 3.11 or newer is required. `tzdata` supplies IANA timezone data on
Windows.

## Run the continuous worker

```powershell
.\.venv\Scripts\Activate.ps1
python -m telemetry.worker
```

The worker creates `data\telemetry.db`, targets one sample per second by
default, and prints each persisted sample as JSON. CPU per-second detection is
retained for diagnostics only; it does not decide the official 15-minute
bucket status. Transient SQLite errors are logged and retried without
re-evaluating the sample; an unrecoverable worker error is logged before the
process exits. Stop it with **Ctrl+C**.

### Accelerated 15-minute analysis demonstration

The worker supports an explicitly isolated 60x demonstration mode. Set these
values in `.env` and restart both the worker and API:

```dotenv
TELEMETRY_SIMULATION_SPEED=60
TELEMETRY_SIMULATION_DATABASE_PATH=data/simulation_60x.db
```

Only speeds `1` and `60` are supported; accelerated mode requires a one-second
simulated sampling interval. At 60x the worker attempts approximately 60
persisted readings per real second. It writes only to the separately marked
simulation database and refuses to use the configured live database or a
historical synthetic dataset. In this mode the dashboard and `/api/health`
identify the run as `ACCELERATED SIMULATION` and report its speed. Restore
`TELEMETRY_SIMULATION_SPEED=1` to return to the real-time database and mode.

The first accelerated run starts at a UTC quarter-hour boundary. Restarts
resume one simulated second after the last stored sample. The generator,
session classifier and bucket scheduler share the same sample-driven clock:
time advances only after a sample has been persisted. The scheduler processes
completed 15-minute trading buckets; it does not use a 30-minute reference
window. This mode is a demonstration, not real-time exchange monitoring.
Historical same-slot baseline learning still requires at least seven valid
comparable trading-day buckets and a configured market calendar. Per-sample
console JSON is disabled in accelerated mode to avoid overwhelming the
terminal; progress is logged once per simulated minute.

All generator output is synthetic and labelled `NSE_SIM`; it is not exchange
telemetry. The generator models these simulation phases in Asia/Kolkata time:
opening 09:15–10:00, midday 10:00–14:30, closing 14:30–15:30, weekday
off-session outside configured market hours, and weekends. The canonical
continuous schedule uses these configurable-in-code assumptions:

| Phase | CPU curve and standard deviation | Throughput curve and standard deviation | RAM mean |
|---|---|---|---|
| Opening | 50% to 72% in the first 10 minutes, then to 54% by 10:00; 4.5 points | 2,000 to 5,300, then 3,200 TPS; 520 TPS | 62% |
| Midday | 54% at the edges, dipping to 46%; 3.5 points | 3,200 at the edges, dipping to 2,400 TPS; 380 TPS | 60% |
| Closing | 54% rising linearly to 82%; 4.5 points | 3,200 rising to 6,600 TPS; 600 TPS | 63% |
| Weekday off-session | Mean 23%; 4.5 points | Mean 210 TPS; 85 TPS | 46% |
| Weekend | Mean 12.5%; 3.5 points | Mean 20 TPS; 12 TPS | 40% |

RAM variation is independent of CPU. Midday also has a 2.5% per-sample
simulation chance of a legitimate burst (+12 CPU points and +1,200 TPS).
Smooth pre-open and post-close ramps reduce discontinuities. These are demo
modeling assumptions, not measured NSE infrastructure ranges or official NSE
operational categories. A custom market schedule other than the canonical
continuous 09:15–15:30 schedule retains the legacy uniform profile sampler.
The detector evaluation uses the canonical continuous schedule.

On its first start, the worker seeds separate CPU reference baselines for
opening, midday, closing, weekday off-session, and weekend contexts. Market
phase baselines use deterministic synthetic reference samples from the
preceding 56 calendar days at 15-minute intervals, filtered through the
persisted market calendar. Each context requires 100 valid observations; a
market-calendar coverage gap or an insufficient count leaves that context
`NOT_READY` and it does not learn around the missing reference. These are
generated reference data, not production historical telemetry. The worker
persists readiness metadata and preserves baseline state and bounded adaptive
history across restarts. The scoring history retains at most 512 values per
context.

For each detector context, the per-second diagnostic detector estimates
expected CPU as the median and uses 2.25 median absolute deviations (MAD), with
a 2-percentage-point minimum floor, as a robust dynamic threshold. The
multiplier was reduced from 3.0 only after the fixed-seed Phase 2.1 evaluation
found severe weekday market-session incidents were missed at 3.0. Session
baseline selection changes the expected value and MAD population; the scoring
formula and thresholds are unchanged. The anomaly score is the positive CPU
residual divided by the MAD-derived robust scale. This per-second detector
uses CPU only; RAM and transaction throughput are contextual here. The
official 15-minute detector independently scores all three metrics, as
described below.
In addition to the single-sample MAD test, a sustained-shift check flags an
observation when the trailing 12-sample median of bounded CPU residual
candidates exceeds 60% of the current adaptive MAD threshold and the current
residual also exceeds that level. Candidate residuals are clipped to the
threshold range so one large spike cannot dominate the window, while a
persistent shift can still accumulate. This check is CPU-only and its
configuration is persisted with detector state.

Eligible, non-flagged samples are held in a 60-sample baseline quarantine before
being released one at a time into the rolling baseline. A flagged sample clears
that context's pending quarantine. Warm-up samples populate the reference
baseline directly; a context without at least 100 baseline samples produces no
alerts. Injected samples are excluded from baseline updates, but the
`anomaly_injected` ground-truth marker is not an input to detection or scoring.
Trusted residuals, bounded suspect residuals, quarantine values, last-evaluation
timestamps and detector configuration are persisted in SQLite and restored on
restart. Residual and quarantine windows are cleared after a gap longer than 60
seconds; the baseline itself is retained. Existing `detector_state` tables are
migrated additively.

Events are stored in the separate `anomaly_events` table. The detector still
evaluates and persists every flagged sample in `anomaly_observations`.
`anomaly_events` represents grouped alerts per detector context: samples for
the same context remain in one alert until three consecutive non-anomalous
samples close it. The alert row tracks its start, last anomalous timestamp,
anomaly sample count, peak score, and close time. Context changes between
opening, midday, and closing can therefore create separate alert events.
Grouping does not change per-sample detection or suppress anomalous
observations.

## Phase 3: local telemetry API and dashboard

The FastAPI service exposes persisted SQLite records to the local dashboard.
It does not run the detector or generate ordinary telemetry. The worker
creates/migrates the SQLite schema at startup. Start or restart the worker
after updating project files, then start the API in separate PowerShell
terminals from the project directory:

```powershell
# Terminal 1
.\.venv\Scripts\Activate.ps1
python -m telemetry.worker

# Terminal 2
.\.venv\Scripts\Activate.ps1
python -m uvicorn telemetry.api:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/dashboard/` in a browser. The dashboard uses
bundled HTML, CSS, and JavaScript with no separate frontend package install or
build step. It polls the API every three seconds, avoids concurrent refreshes,
and suspends polling while the page is hidden. It retains the last successful
response during an API error and identifies old samples as stale.

The API uses the same `DATABASE_PATH` environment setting as the worker
(default `data\telemetry.db`). Its endpoints are:

- `GET http://127.0.0.1:8000/api/health` — reports whether the existing database
  and required tables are readable, plus `mode` and `simulation_speed`.
- `GET http://127.0.0.1:8000/api/telemetry?limit=100` — recent samples,
  newest first, with CPU, RAM, throughput, workload context and `NSE_SIM`
  source label.
- `GET http://127.0.0.1:8000/api/telemetry/15m?limit=100` — persisted,
  completed official 15-minute CPU, RAM, and TPS decisions, including
  independent baselines, high/low scores, readiness, continuity, and
  explanations, newest first. Optional filters are `trading_date=YYYY-MM-DD`,
  `session=opening|active_trading|closing`, and `status=NORMAL|ANOMALOUS|
  HIGH_ANOMALY|LOW_ANOMALY|INSUFFICIENT_DATA|WARMING_UP|
  PENDING_CONFIGURATION`.
- `GET http://127.0.0.1:8000/api/anomaly-events?limit=100` — persisted,
  per-second CPU diagnostic events, newest first. These events are not official
  bucket anomaly decisions.
- `GET http://127.0.0.1:8000/api/telemetry/early-warnings?limit=100` — persisted
  five-minute early-warning decisions. The endpoint evaluates only the latest
  completed window, matching the worker scheduler; dashboard requests do not
  backfill every historical window.
- `GET http://127.0.0.1:8000/api/history?days=7` — timestamped reference
  means and coverage for 7, 15, or 30 days.

The limit must be from 1 to 500. Empty tables return an empty `items` list.
If the database is missing or its required schema is unsupported, health
reports `degraded` and data endpoints return HTTP 503; the API does not create
or repair the database. Database reads use SQLite read-only mode.

### Official 15-minute bucket analysis

The worker continues to collect CPU, RAM, and transaction throughput once per
second. A background scheduler aggregates only completed trading-session
buckets (half-open 15-minute intervals, 900 expected readings). Session phases
are opening (09:15–10:00 IST), active trading (10:00–14:30 IST), and closing
(14:30–15:30 IST). Baselines compare the same session and exact local 15-minute
slot, selecting the seven most recent valid comparable trading-day buckets
after searching 7, 14, and at most 28 prior trading dates.

The `market_calendar_dates` table is intentionally fail-closed. If
`MARKET_CALENDAR_PATH` is unset or blank, the worker loads an explicit 2026
calendar from the weekday holidays supplied for this project and records all
365 Asia/Kolkata calendar dates. Ordinary weekdays not listed as holidays are
marked as trading dates; weekends and holidays are non-trading. The 2026-11-08
Muhurat date is recorded as `SPECIAL_SESSION_PENDING_TIMINGS` and is not
scheduled as a regular session. No Muhurat timing is assumed. The loader
upserts calendar rows, so worker restarts do not duplicate them. This is the
user-provided holiday list, not an independently verified exchange notice.

To override it, configure `MARKET_CALENDAR_PATH` to a CSV with
`local_date,is_trading_day,calendar_source` columns. Include explicit
`is_trading_day=false` rows for holidays; dates absent from the source remain
non-trading. Calendar rows are loaded into the currently selected database
(live or isolated accelerated simulation) when the worker starts. No dates
outside 2026 are inferred by the built-in calendar.

Completed bucket summaries, legacy CPU baseline snapshots, and independent
metric decisions are stored additively in `telemetry_buckets_15m`,
`cpu_bucket_baselines_15m`, `official_bucket_decisions_15m`, and
`metric_bucket_decisions_15m`. Every metric has its own target median,
historical median/MAD, scale, directional scores, status, and continuity
counter. The legacy CPU tables/response fields remain available for
compatibility; the metric decision rows are the official per-metric outcomes.

Each metric learns only from valid prior buckets for the same market session
and exact 15-minute slot. It searches 7, then 14, then at most 28 prior trading
days and uses up to seven valid buckets. Readiness is `INSUFFICIENT_DATA` for
0–2 buckets, `WARMING_UP` for 3–6, and `BASELINE_READY` for 7. Injected,
structurally invalid, incomplete-for-that-metric, duplicate, confirmed
anomalous, and previously anomalous-for-that-metric buckets are excluded from
learning. A complete injected target can still be detected, but does not enter
future baselines. Per-second diagnostic flags do not control official bucket
decisions.

The shared scoring method is
`Scale = max(1.4826 * historical MAD, metric scale floor)`,
`high = (target median - historical median) / Scale`, and
`low = (historical median - target median) / Scale`. Either directional score
meeting the metric threshold generates an immediate `HIGH_ANOMALY` or
`LOW_ANOMALY`; otherwise the metric status is `NORMAL`. Current defaults are
CPU threshold/floor 6.0/1.0 percentage point, RAM 6.0/1.0 percentage point,
and TPS 5.0/150 TPS. These are selected from the synthetic tuning split and
are not production-validated. Overrides are `BUCKET_CPU_SCORE_THRESHOLD`,
`BUCKET_CPU_MAD_SCALE_FLOOR_PCT`, `BUCKET_RAM_SCORE_THRESHOLD`,
`BUCKET_RAM_MAD_SCALE_FLOOR_PCT`, `BUCKET_TPS_SCORE_THRESHOLD`, and
`BUCKET_TPS_MAD_SCALE_FLOOR_TPS`. An empty CPU threshold retains the legacy
CPU response's `PENDING_CONFIGURATION` compatibility state; the independent
metric detector continues using its automatic default.

Run the isolated multi-metric tuning/holdout evaluation and write its JSON
report:

```powershell
python -m telemetry.evaluation_bucket_scoring --output reports/phase11_multi_metric_evaluation.json
```

The evaluation scores CPU, RAM, and TPS separately across all 25 session slots.
It uses different tuning and holdout scenario distributions and reports
precision, recall, F1, false-positive rate, direction accuracy, and decision
delay per metric and session. It includes normal and natural workload changes,
mild/moderate/severe high and low shifts, sustained and short-lived events, and
single-/multiple-metric combinations. A short-lived event that does not change
the 15-minute median is intentionally expected to remain undetected. The
results are controlled synthetic measurements only and do not establish
production accuracy or real-exchange performance.

If dates are absent from both the built-in 2026 calendar and any configured
CSV, the bucket engine does not infer weekdays as exchange trading days.
Calendar configuration is additive; existing telemetry and historical rows
are not changed.

Run the fixed-seed controlled evaluation and optionally write its versioned
JSON report (existing files are never overwritten):

```powershell
python -m telemetry.evaluation_15m --output data/evaluations/option_b_15m_evaluation_v1.json
```

The current 12-scenario synthetic protocol evaluates the legacy comparator,
not the new historical bucket baseline. Its 9 classifiable windows
contained 6 normal targets and 3 CPU incidents. The measured result was 0/6
false positives, 0/3 false negatives, precision 1.0, recall 1.0, F1 1.0, and
mean reporting delay 700 seconds (individual incident delays: 600, 900, and
600 seconds). Three additional scenarios were correctly reported as
`SESSION_MIXED`, `INSUFFICIENT_DATA`, or `INSUFFICIENT_REFERENCE` and excluded
from classification metrics. This small, controlled synthetic evaluation
includes pre-populated per-second anomaly evidence for selected incidents; it
does not re-evaluate the existing per-second detector, establish accuracy on
real telemetry, or support a production-readiness claim.

### Seven-day historical synthetic telemetry

Generate a deterministic, one-second-resolution dataset into a dedicated
SQLite file, separate from the live worker database:

```powershell
python -m telemetry.historical_dataset
```

By default this creates `data\historical_synthetic_7d.db` for the half-open
seven-day interval starting `2026-10-26T00:00:00+05:30`, containing 604,800
samples. Timestamps are stored in UTC and workload sessions are assigned in
Asia/Kolkata using the worker's configured `MARKET_SESSIONS`. Override the
start, output, seed, or duration with `--start`, `--output`, `--seed`, or
`--days`. Existing output files are not overwritten unless `--overwrite` is
passed, and the utility refuses to use either configured worker database as
output.

The dataset reuses the existing time-dependent opening, midday, closing,
off-session, and weekend generator patterns. Its historical-only RAM output
adds seeded CPU/TPS residual terms to the generator's RAM sample to introduce
a documented, reproducible load correlation; the live generator is unchanged.
Rows and database metadata identify their origin as
`historical_synthetic`/simulation-only. This is simulated market activity, not
actual exchange data. The command validates persisted row count, timestamp
range, missing/duplicate seconds, session and weekday/weekend distribution,
metric min/max/median/p05/p95/p99, CPU/RAM/TPS correlations, and database size,
then prints a JSON report.

Optionally run the 15-minute analyzer against this historical database only:

```powershell
python -m telemetry.historical_dataset --analyze-15m
```

This persists offline window statuses in the historical file and reports their
counts. The generated week has no labeled injected incidents, so these results
support coverage/session-path validation only and do not produce accuracy
metrics. Keep `telemetry.evaluation_15m` as the separate controlled labelled
scenario evaluation. The worker uses `DATABASE_PATH` in real-time mode and the
separate `TELEMETRY_SIMULATION_DATABASE_PATH` in accelerated mode; both refuse
to use a database marked with historical-dataset metadata. The dashboard's
existing 7/15/30-day view continues to use its separately configured historical
CSV; it is not silently redirected to either SQLite database.

### Historical mean dashboard

The dashboard offers 7-, 15-, and 30-day historical windows via
`GET /api/history?days=7` (also `15` or `30`; other values return HTTP 422).
Historical results come only from the isolated
`HISTORICAL_DATASET_PATH` file (default
`data\reference_v2\samples.csv`). They are labelled `NSE_SIM` and are not merged into
the production/demo SQLite database or the current live telemetry cards and
charts. The existing SQLite database currently provides only its own recent
persisted stream; it is not used to fill the reference history.

The API uses the half-open UTC window `[as_of_utc - N days, as_of_utc)`, so the
start is included and records at or after the as-of time are excluded. Overall
CPU, RAM, and throughput metrics are sample-weighted arithmetic means of
timestamped records in that interval, in `%`, `%`, and transactions/second.
The CPU chart plots arithmetic means grouped by Asia/Kolkata calendar day.
Coverage reports the number of records compared with the expected one-minute
sample count, the observed timestamp range, and whether the entire requested
window meets the completeness check. Partial coverage is shown as partial;
empty history has no displayed mean. Missing or malformed reference data
returns HTTP 503 and is shown as an explicit dashboard error. No records are
fabricated, repeated, or extrapolated.

`reference_v1` remains unchanged and contains 14 days. The separate
`reference_v2` dataset contains 35 complete days generated from 2026-09-28
through 2026-11-02 at one-minute intervals with fixed seed `3502`. Its manifest
records the generator configuration and validation. The API filters every row
to the requested interval ending at the current UTC time, so future-dated
synthetic samples in the fixed dataset are not included. It verifies timestamp
cadence and coverage before marking a window complete. The data are generated
modeling assumptions, not measured exchange telemetry.

The v2 dataset was generated with the existing isolated dataset generator:

```powershell
python -m telemetry.reference_dataset generate --output .\data\reference_v2 --seed 3502 --version reference_v2 --start-date 2026-09-28 --days 35 --interval-seconds 60
```

Generation refuses to overwrite an existing output directory. The checked-in
manifest and validator output record the exact deterministic settings and
SHA-256.

### Phase 3.5B session-aware detector evaluation

The Phase 2.4 detector implementation and thresholds were not changed. The
existing evaluation harness was run with its in-process market schedule set to
the canonical continuous `09:15-15:30` session and separate evaluation seeds
350211-350215. The detailed results are isolated in
`data/evaluations/phase3_5b_session_aware_seeds_350211-350215.json`; they do
not replace historical evaluation outputs. The run measured 4,133/15,000
normal false positives and 648/3,500 transition false positives, versus the
established Phase 2.4 baseline of 4/15,000 and 0/3,500. These results expose a
material regression on the session-aware workload, especially for opening and
closing samples. No threshold tuning or detector changes were made; detector
use with this workload requires a separate decision.

### Phase 3.5C evaluation protocol correction

Run the isolated, versioned protocol report with:

```powershell
python -m telemetry.evaluation_phase35c
```

It refuses to overwrite `data/evaluations/phase3_5c_evaluation_v1.json`.
The original Phase 2.4 evaluation is rerun with its documented split schedule
and seeds (21027–21031). Canonical `09:15-15:30` generator scenarios are a
separate result, with development seeds 350221–350223 and reserved holdout
seeds 350224–350228; no detector tuning is performed on either cohort.
Transition results use exact chronological boundary timestamps and report the
boundary sample separately from the next 60 normal samples. The separate
`reference_v2_csv_replay` section actually reads the timestamped CSV in order,
uses rows only through its documented fixed cutoff, and reports the CSV hash.
It is not interchangeable with generator-based scenarios. The dataset is
synthetic `NSE_SIM` data, not measured exchange telemetry. This protocol does
not modify the Phase 2.4 detector, historical results, datasets, or database.

### Phase 4.1 isolated anomaly-candidate comparison

Run the chronological comparison with:

```powershell
python -m telemetry.evaluation_phase41
```

The command refuses to overwrite
`data/evaluations/phase4_1_candidate_comparison_v1.json`. It reads only
`reference_v2` CSV rows through the documented fixed cutoff, verifies the CSV
hash against its manifest, and splits complete Asia/Kolkata calendar days
chronologically into training, validation, and holdout sets. Forecasting and
Isolation Forest thresholds are calibrated to a one-percent validation false
positive target; the adaptive statistical candidate uses the same validation
period and only updates from unflagged, non-injected CPU samples. No opening,
midday, or closing thresholds are specified. The report separates normal
chronological holdout observations, controlled CPU-increase incidents, and
session-boundary versus subsequent-sample false positives. All data is
synthetic `NSE_SIM`; these results are not actual exchange behavior. The
comparison does not select a winner or modify Phase 2.4.

### Phase 4.3 CPU-forecast false-positive experiment

The Phase 4.3 experiment adds an isolated causal rolling-median residual
candidate and compares it with the unchanged Phase 2.4, Phase 4.1, and
Phase 4.2 implementations:

```powershell
python -m telemetry.evaluation_phase43
```

The corrected v2 protocol creates `data/reference_v5/` from the existing
session-aware generator (seed `4319`, local start date `2026-08-31`, 42 days,
one-minute cadence, `Asia/Kolkata`, `09:15-15:30`). It also reports comparison
results from `reference_v2`, `reference_v3`, and the previously evaluated
`reference_v4`. The report is written only if
`data/evaluations/phase4_3_cpu_forecast_v2.json` does not already exist. The
new dataset is clean synthetic `NSE_SIM` infrastructure telemetry, not measured
NSE data; its workload shapes and variability are generator assumptions. The
earlier v1 report is preserved as an exploratory result and is superseded by v2.

The forecasters share the same training samples and architecture. Training is
chronological; suspected CPU values are excluded from training/calibration and
replaced in lag-feature history using only earlier accepted values. Thresholds
use clean validation scores only, with suspected validation rows/windows
excluded. The new `reference_v5` chronological holdout is not used for fitting
or calibration. The report distinguishes full-holdout normal metrics from the sampled-window
subset, separates transition boundary rows from the following ten samples,
and evaluates independent +5/+15/+30 CPU-point incidents at one- and
20-sample durations. Existing `reference_v2`, `reference_v3`, reports,
detector behavior, and database are not modified; the new results do not
supersede Phase 2.4 acceptance evidence or select a production detector.

### Controlled live demo injection

The dashboard offers a demo-only control for a running worker. Select CPU,
RAM, and/or TPS; choose a HIGH or LOW direction, an exact target value, and a
simulated duration of 30, 300, 450, 600, 900, or 1,800 seconds. An optional
local start time can schedule the injection. The worker applies the target
values to generated samples, which retain the `NSE_SIM` source and are marked
`DEMO INJECTED`. The samples continue through the diagnostic per-second CPU
detector, but only completed 15-minute buckets produce official decisions.
Injected samples and their buckets are excluded from baseline learning. The
API only queues commands; it never creates telemetry or alerts. The dashboard
reports affected sample timestamps and displays persisted bucket decisions.
Detection is not guaranteed for every target or workload; verify that the
same-session, same-slot historical baseline is ready before the demonstration.

The start, status, and stop endpoints are restricted to loopback clients and
reject cross-origin browser requests. Keep Uvicorn bound to `127.0.0.1` as in
the command above; do not expose this demo service to a network. An active
injection automatically expires after its requested duration, and the Stop
button cancels it earlier. A second start while a command is pending/active is
rejected. The CLI `--anomaly-start-sample` option remains available; avoid
combining it with dashboard injection for a demo.

## Deterministic detector evaluation

Run the reproducible synthetic scenario suite and print its per-context and
per-incident JSON report:

```powershell
python -m telemetry.evaluation
```

The command reports the primary seed and aggregate/per-seed results for five
fixed seeds (21027–21031).

The evaluation uses seed `21027`, a fixed reference end time, and 500 normal
samples for each of six timestamped scenarios: weekday opening, midday,
closing, off-session, Saturday, and Sunday (3,000 normal samples total).
Each scenario uses its own deterministic random stream and controlled
timestamps. Samples are generated with the existing bounded synthetic generator.
Each anomaly incident is a fixed CPU increase above that profile's initial
reference median; the matrix covers +5, +15, and +30 percentage points for 1-
and 20-sample durations, with one incident per scenario. Each incident follows
12 deterministic normal observations so the residual window reflects an
already-running worker. Incident detection means at least one flagged sample
during the incident. Sample-level rates use anomalous samples as the
denominator. Detection delay is measured in samples from incident start, and
repeat observations are separately reported from grouped alert counts. The
evaluation flag labels ground truth only; the detector scores CPU and workload
profile, not the flag.

It also compares the shared weekday-session reference against exploratory
opening, midday, and closing references built from 56 days of deterministic
15-minute synthetic samples. Each separate candidate has at least 120 reference
samples. This is an evaluation only; the worker continues to use the shared
market-session baseline unless later evidence supports migration.

For Phase 2.4 safeguards, the primary seed had 0/3,000 normal false positives.
Across five seeds there were 4/15,000 false positives (0.0267%): all four
occurred in weekday off-session observations (4/2,500); the other five
contexts had zero. +5-point incidents remained undetected (0/30 for both
durations). Sustained +15-point incidents were detected in 30/30 tests, with
519/600 anomalous samples detected (86.5%) and a 2.7-sample/second mean delay
across seeds. These observations grouped into 30 alerts, with 489 repeated
anomaly observations within those incidents. Brief +15-point incidents were
detected in 15/30 tests (50%); severe +30-point incidents were detected in
30/30 tests for both durations, with 100% sample detection for sustained
incidents. The 700-sample context-transition sequence had 0 false alerts. The
primary-seed sustained +15 result was 103/120 samples (85.8%) with 2.83-sample
mean delay; these are synthetic evaluation measurements, not real exchange
performance or production-readiness evidence.

### Phase 2.11 session-specific variability experiment (rejected)

The evaluation-only candidate is run with:

```powershell
python -m telemetry.session_variability_evaluation
```

It retains the shared weekday market-session expected CPU median, but estimates
MAD separately for opening (09:15–10:00), midday (12:30–14:00), and closing
(14:30–15:30) from 56 days of deterministic synthetic reference samples. The
Phase 2.4 threshold multiplier, floor, sustained residual rule, and production
worker are unchanged.

On reserved seeds 93047111–93047115, the paired baseline had 2/15,000 normal
false positives and 5/3,500 transition false positives; the candidate had
7/15,000 and 5/3,500, respectively. Both detected 0/30 sustained +5 incidents.
Sustained +15 detection was 30/30 for both (534/600 baseline samples and
540/600 candidate samples); sustained +30 was 30/30 for both. The candidate
fails the +5, normal false-positive, and zero-transition-false-positive
criteria and is rejected. Phase 2.4 remains active. Results are synthetic and
do not establish real infrastructure performance.

### Phase 2.10 intraday-median experiment (rejected)

Run the isolated, evaluation-only comparison with its reserved seeds:

```powershell
python -m telemetry.intraday_evaluation
```

The experiment uses validation seeds 93047011–93047015, with development seeds
21027–21029 excluded from validation. It estimates synthetic expected CPU
medians from 56 days of 15-minute reference samples for weekday opening
(09:15–10:00), midday (12:30–14:00), and closing (14:30–15:30), Asia/Kolkata
time. Other market-session times fall back to the shared weekday-session
median. The shared Phase 2.4 MAD threshold and sustained-residual rule are
unchanged. This component is not connected to the worker or SQLite persistence.

On the reserved five-seed comparison, the baseline had 63/15,000 normal false
positives and the candidate had 25/15,000; both had 0/3,500 transition false
positives. Sustained +5 detection remained 0/30 for both. Sustained +15
detection fell from 30/30 (528/600 samples) to 20/30 (379/600); the candidate
missed all ten opening and midday incidents and detected all five closing
incidents. Sustained +30 remained 30/30 for both. The candidate fails the +5,
normal false-positive, and +15 acceptance criteria and is rejected; Phase 2.4
remains active. These are synthetic holdout measurements, not production
performance.

Against the Phase 2.3 reference, false positives changed from 5/15,000 to
4/15,000. Sustained +15 incident detection remained 30/30; measured sample
recall increased from 72.5% to 86.5% and mean delay decreased from 5.5 to 2.7
samples. This comparison now includes the documented 12-sample normal prelude
before each incident, which models a detector already receiving telemetry. In
a separate seed-21027 no-prelude diagnostic, sustained +15-point incidents were
still detected in 6/6 contexts, with 72.5% sample recall and 5.5-sample mean
delay. +5-point incidents remain indistinguishable from normal variation in
these scenarios. Results are scenario-dependent and should not be generalized
beyond this synthetic test.

The separate market-session baseline candidate had 120 opening, 240 midday,
and 160 closing reference observations. Its thresholds were 23.92, 22.22, and
20.79 CPU points, respectively, versus 22.64 for the shared profile. On 500
normal samples per subprofile, it produced 9 closing false positives (9/1,500,
0.6%) and did not detect any of the +15 brief or sustained incidents in those
three contexts; it detected all +30 incidents. It therefore did not improve
the target moderate sensitivity and was not adopted. The synthetic generator
uses the same CPU range throughout the configured market session, so narrower
time buckets do not have a distinct modeled CPU behavior to learn.

The gradual-change scenario raises CPU by 0.5 points per second for 60 seconds
in the weekday midday context, without setting the injection ground-truth flag.
The first detection occurred after 33 samples/seconds; 27 samples were flagged
and the baseline median did not move. Additional 120-sample slopes show the
adaptation trade-off: at +0.1 points/second there was no detection and the
baseline moved 1.565 points; at +0.25, +0.5 and +1.0 points/second, first
detection delays were 62, 33 and 19 samples, with baseline movement of 0.245,
0 and 0 points, respectively. The quarantine delays learning but does not
eliminate contamination from sufficiently slow, sub-threshold drift.

With the same fixed scenarios before the sustained-shift check, the 2.25 MAD
multiplier alone had 0/3,000 normal false positives; it detected +15-point
incidents in 3/6 contexts for both durations and +30-point incidents in 6/6
contexts. Adding the residual-shift check raises normal false positives to
1/3,000, while sustained +15-point incident detection improves to 6/6 at
72.5% sample detection and 5.5-sample mean delay. Severe +30-point detection
and transition behavior remain unchanged. The improvement trades one
false-positive sample in this fixed normal set for sustained moderate-shift
sensitivity; modest incidents and brief +15-point weekday market incidents
remain undetected.

To select a different SQLite file:

```powershell
python -m telemetry.worker --database .\data\demo.db
```

## Configure market sessions

Edit `.env` and set `MARKET_SESSIONS` to one or more comma-separated
24-hour windows in Asia/Kolkata. For example:

```dotenv
MARKET_SESSIONS=09:15-15:30
```

The canonical continuous schedule uses start-inclusive, end-exclusive phase
boundaries. Non-canonical/custom schedules retain the legacy uniform sampler
and inclusive session ends for reproducibility; gaps remain weekday
off-session. The historical evaluation scripts retain their prior split
schedule and are unchanged. Production/demo generation should use the
continuous setting above to enable the session-specific workload curves.
Weekends use the weekend workload regardless of configured market windows.
`SAMPLE_INTERVAL_SECONDS` controls the sampling interval (default `1`);
`DATABASE_PATH` sets the default SQLite file.

## Generate and validate the clean reference dataset

Phase 3.4B generates an isolated, versioned CSV reference set without opening,
migrating, or writing the worker SQLite database or detector baseline. From the
project directory, run:

```powershell
python -m telemetry.reference_dataset generate
python -m telemetry.reference_dataset validate --output .\data\reference_v1
```

The default output is `data\reference_v1\`, containing `samples.csv` and
`manifest.json`. Generation refuses to use an output path that already exists;
choose a new versioned directory rather than replacing an earlier dataset.
`samples.csv` retains UTC timestamps, CPU, RAM, throughput, the `NSE_SIM` label,
and the serialized workload/session context. It contains only normal generated
samples; the existing `anomaly_injected` context value is `false`, and there
are no anomaly ground-truth labels or demo injection IDs.

The reproducible defaults are seed `3402`, 14 complete local calendar days
starting Monday 2026-10-19, and a 60-second interval on the canonical
`09:15-15:30` Asia/Kolkata schedule. This includes ten weekdays and four
weekend days. The 60-second grid lands exactly on all four session boundaries;
validation checks each weekday's 09:15, 10:00, 14:30 and 15:30 sample and checks
the transitions across the whole timestamp sequence. The manifest records the
settings, SHA-256, measured session statistics, daily distribution comparisons,
boundary checks, and same-configuration regeneration result. For example, an
interval of 300 seconds is also boundary-aligned and can be selected in code
when a smaller test dataset is useful.

CPU, RAM and throughput curves, variability, and normal midday bursts are
synthetic generator assumptions, not measured exchange behaviour. This
dataset is not actual NSE telemetry and is separate from historical evaluation
outputs, injection data, production/demo SQLite data, and detector state. This
phase does not run or tune a detector evaluation.

## Demonstrate a controlled CPU anomaly

The anomaly is disabled unless `--anomaly-start-sample` is supplied. This
example injects 10 consecutive samples at 95% CPU beginning with sample 30:

```powershell
python -m telemetry.worker --anomaly-start-sample 30 --anomaly-duration-samples 10 --anomaly-cpu-pct 95
```

Anomaly injection changes only the synthetic CPU reading and is marked in the
stored workload context. The detector does not use this ground-truth marker;
injected CPU spikes are assessed like other observations and flagged spikes are
excluded from its baseline. It does not change the `NSE_SIM` source label.

## Run tests

```powershell
python -m pytest
```

## Scope and limitations

- Live Phase 11.18 skips evaluations when the trailing 60-second window crosses
  a 15-minute slot or session boundary; anomalies in those windows may be
  missed or detected late.
- A trailing window can still contain injected samples briefly after an
  injection ends, so it may continue to flag the anomaly for a short time.
- Samples are generated locally and are not calibrated against real exchange
  infrastructure.
- Workload profiles and the historical detector reference are synthetic
  bounded random ranges; they do not model production dependencies or measured
  market behavior. The learned adaptive state is demonstration state, not a
  production-calibrated detector.
- The residual-shift check and quarantine are fixed statistical safeguards;
  their synthetic test set does not establish real-world rates.
- Baseline contamination remains possible for sufficiently gradual changes
  that stay below both the point and sustained residual thresholds. A 60-sample
  quarantine delays updates; it cannot reliably distinguish slow drift from
  legitimate workload adaptation.
- Separate opening/midday/closing baselines were measured but not adopted:
  they did not improve +15-point incident detection and increased false
  positives in the closing test context.
- Session windows are same-day intervals and do not support overnight spans.
- The detector groups samples by weekday market session, weekday off-session,
  or weekend profile; it does not model finer-grained intraday seasonality.
- No dashboard or Elasticsearch integration is included.
