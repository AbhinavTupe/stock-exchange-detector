# Phase 11.6D Market Calendar and Reference Sufficiency Validation

## Result

**56-day recommendation: PASS for the tested 2026 calendar window and
user-provided calendar; not a universal or real-exchange guarantee.**

At 15-minute sampling, filtering reference samples against the persisted 2026
calendar produced **111 opening, 666 midday, and 148 closing observations** in
the 56-calendar-day window. Each phase exceeds the unchanged 100-observation
readiness rule. The opening margin is 11 samples (11%); this is a modest
calendar-specific buffer, not a large safety reserve.

The smallest period that passed in the tested window was 50 calendar days
(102/612/136), leaving only two opening samples above readiness. **56 days is
the smallest period recommended here for operational margin**, but must be
rechecked for other end dates/calendar sources.

## Calendar and builder inspection

- [telemetry/market_calendar_2026.py](../telemetry/market_calendar_2026.py)
  creates explicit 2026 calendar rows, excluding weekends and the listed
  holidays. The Muhurat date is intentionally marked non-trading because
  timings are pending.
- The persisted calendar was found in
  [simulation_60x.db](../data/simulation_60x.db): 365 rows from 2026-01-01
  through 2026-12-31, of which 245 are marked trading days.
- [telemetry/detector.py](../telemetry/detector.py:53)
  `build_reference_baselines()` currently generates synthetic samples at
  15-minute intervals and groups by `workload_profile`. It does **not** query
  `market_calendar_dates`, and it does not produce phase-specific baselines.
- The live [telemetry.db](../data/telemetry.db) has no
  `market_calendar_dates` table. The user-provided 2026 calendar is only
  persisted in the accelerated simulation database inspected here.
- The project README states that the calendar is user-provided, and not an
  independently verified exchange notice. Thus these are actual persisted
  project-calendar calculations, not independently certified exchange
  holidays.

The calendar logic excludes weekends, listed holidays, and the pending
special-session date. The reference builder, as currently implemented, does
not exclude any of them. The counts below are a read-only calendar-filtered
calculation; no implementation was changed.

## Calculation method

The calculation used:

- Fixed reference end: `2026-11-05T08:44:53+00:00` (14:14:53 IST).
- 15-minute timestamp increments, matching the reference builder.
- The project session definition `09:15–15:30` IST.
- The persisted `market_calendar_dates` trading-day flags.
- Existing deterministic generator seed `20261030`.
- Only generated samples whose IST local date is explicitly marked
  `is_trading_day = 1` were counted.

The half-open sample interval spans 29 local calendar dates for a 28-calendar-
day duration because the start and end are at the same time of day. The first
date begins at 14:14:53 IST and contributes no opening observations; the final
date ends at 14:14:53 IST and contributes no closing observations. These
partial-boundary effects are included in the observed counts.

## Calendar-adjusted results

| Calendar period | Trading dates in window | Weekends excluded | Weekday holidays excluded | Opening | Midday | Closing | All >=100? |
|---:|---:|---:|---:|---:|---:|---:|:---:|
| 28 days | 20 | 8 | Oct 20 | 57 | 342 | 76 | No |
| 46 days | 32 | 13 | Oct 2, Oct 20 | 96 | 574 | 124 | No |
| 56 days | 38 | 16 | Sep 14, Oct 2, Oct 20 | 111 | 666 | 148 | Yes |
| 70 days | 48 | 20 | Sep 14, Oct 2, Oct 20 | 141 | 846 | 188 | Yes |

Counts are lower than the no-holiday 11.6C estimates because the persisted
calendar excludes the listed weekday holidays and because window endpoints
cut through partial sessions.

### In-window dates and completeness

The calendar table contains an explicit row for every date in every window:
**zero missing calendar dates**. The project calendar marks 245 dates in 2026
as trading days. The evaluated windows contain respectively 20, 32, 38, and 48
trading dates.

The telemetry data in `simulation_60x.db` is not a historical archive for
these windows: it contains 26,181 samples for **2026-11-03 only**. On that
date, all regular sessions are complete in the stored sample stream:

- Opening: 2,700/2,700 one-second samples.
- Midday: 16,200/16,200.
- Closing: 3,600/3,600.

No persisted telemetry samples were found for the other trading dates in these
reference windows. Therefore, the phase counts above are calendar-filtered
**synthetic reference opportunities**, not counts of independent observed
historical telemetry days. The builder itself still synthesizes its references
and ignores the persisted calendar.

## Minimum reliable period

Searching calendar-day periods against the same fixed end time, persisted
calendar, sample cadence, and phase windows found:

- 46 days: opening 96 — fails.
- 50 days: opening 102, midday 612, closing 136 — first tested period to pass,
  but only two opening observations above the minimum.
- 56 days: opening 111, midday 666, closing 148 — passes with 11 extra opening
  observations and 48 extra closing observations.
- 70 days: opening 141, midday 846, closing 188 — larger margin but older
  reference population.

The reference history cap is 512 samples. If the future implementation retains
the existing cap, midday values collected above 512 will be truncated before
scoring; the 56-day opening and closing values remain below the cap. This
changes retained counts, not readiness sufficiency.

## Recommendation and limitations

1. **Recommended reference strategy:** 56 calendar days at the existing
   15-minute interval, with actual trading-day filtering and per-phase valid
   counts.
2. **Expected counts for this window:** opening 111, midday 666 collected
   (maximum 512 retained under the existing cap), closing 148.
3. **Can all three reach 100?** Yes, for this fixed endpoint and the persisted
   project 2026 calendar.
4. **56-day verdict:** **PASS** for this calendar window, but only a modest
   opening margin. 50 days is the arithmetic minimum here, not the reliable
   recommendation.
5. **Implementation requirement:** the reference builder must explicitly use
   the approved trading calendar and count valid phase-specific observations;
   current code does neither. No change was made in this audit.

Limitations:

- The persisted holiday calendar is project-supplied and not independently
  verified against exchange notices.
- Calendar rows exist only in the inspected simulation database; the live
  telemetry database has none.
- Only one trading date of telemetry is persisted. The report cannot establish
  that real historical observations exist for 56 days.
- Dates beyond 2026 are not covered by the built-in calendar.
- Results depend on the fixed end timestamp and window boundary alignment.
- This is a sufficiency calculation, not an evaluation of alert quality,
  baseline representativeness, or detector reliability.

No source/configuration changes, detector changes, or database writes were
performed.
