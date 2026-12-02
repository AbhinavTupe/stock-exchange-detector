# Experimental CPU/RAM/TPS Forecasting Protocol

Status: pre-registered before data generation, model fitting, or evaluation.

## Scope and data

This is an isolated experiment only. It will not be connected to live detection,
detector defaults/configuration, or the dashboard. Use only newly generated clean
synthetic history, with seeds other than `111018`, `211130`, and
`2026120100`-`2026120102`. Reuse the repository's existing synthetic-history
generator and forecasting/evaluation helpers where their semantics fit; record
the generator and seed in the results. Do not use any existing frozen evaluation
reports as tuning data. If telemetry databases are needed for reference, open
them read-only; the primary evaluation data must remain newly generated clean
synthetic history. Labelled scenario data from
`reports/phase11_18_scenario_protocol_20261201.json` is reserved for the
information-only anomaly interaction analysis and must not be used for feature
or hyperparameter tuning.

Generate 35 complete local days beginning Monday, 2026-06-01, at one-second
observation intervals with the existing `reference_dataset` generator
(`reference_v2`). Predict every 15 seconds using all one-second observations.
Use clean-history seed `734291`, LightGBM seed `734295`, and day-bootstrap seed
`734296`. For the separate information-only labelled scenario generation,
override the source generator's frozen seeds in memory with reference,
validation, and test seeds `734292`, `734293`, and `734294`, respectively; do
not modify its frozen protocol file.

## Forecast target and cadence

Predict at timestamps `t` on a 15-second cadence. For each of CPU, RAM, and TPS,
the target at `t` is the arithmetic mean of the metric's observations whose
timestamps are in `(t, t + 60 seconds]`. This is a fixed 60-second-ahead
forecast target; no observation at or after `t` may enter a feature. A target
is missing if its 60-second future window is incomplete.

## Features

Use only observations timestamped strictly before `t`. Predeclared features for
each metric are:

* Means over the trailing 15, 30, 60, and 300 seconds, excluding `t`.
* Trailing 60-second standard deviation, excluding `t`.
* Session phase, 15-minute slot-of-session, time-of-day, and weekday derived
  from the prediction timestamp/session metadata.
* Same-slot reference median and median absolute deviation (MAD), calculated
  from matching 15-minute slots on prior days only. No current/future-day
  observations contribute to a reference.

Rows lacking complete trailing windows or prior-day reference history are
excluded rather than imputed from future data.

## Splits and tuning

Split chronologically by complete session/day into train, validation, and test.
Use train 2026-06-01 through 2026-06-14, validation 2026-06-16 through
2026-06-21, and test 2026-06-23 through 2026-06-28, inclusive in local time.
The intervening full days are purge gaps, exceeding the 60-second horizon.
The extra generated days after the test range are context only for complete
future windows and must not contribute test rows. Store exact ranges and row
counts with the results. Tune only against the validation split. Select the
shared configuration by averaging validation pinball loss equally across
quantiles within each metric, normalizing each metric's mean by that metric's
training-target interquartile range, then averaging the three metric scores
equally. Freeze the selected model configuration before evaluating the test
split, which is evaluated exactly once. Do not use test results to revise
features, splits, or configurations. Disclose any bug-forced test rerun and its
cause.

## Models

Pin and record Python/LightGBM and random seeds. Compare:

1. **Rolling-statistics baseline:** same-slot median of eligible prior-day
   60-second target means, plus a recent-offset equal to the trailing
   60-second mean at `t` minus that same-slot median. This is equivalent to
   forecasting the trailing mean, with the seasonal reference and offset
   retained separately for diagnosis.
2. **LightGBM quantile regression:** independently fit quantile objectives at
   `q = 0.05`, `0.50`, and `0.95`, using the same fixed feature set. The
   predeclared validation-only grid is:
   * `num_leaves`: 7 or 15
   * `learning_rate`: 0.03 or 0.07
   * `n_estimators`: 100 or 250
   * `min_child_samples`: 10 (fixed)

   Select a shared hyperparameter tuple by lowest validation mean pinball loss
   averaged equally over the three quantiles and three metrics. Resolve ties
   by fewer estimators, fewer leaves, then lower learning rate. Use a fixed
   seed for all fits.
3. **Naive last-value:** the most recent observation strictly before `t`,
   repeated as the point prediction (and for quantile-specific pinball
   comparisons).

## Evaluation and uncertainty

Report, by metric and by session phase, MAE and RMSE for point forecasts;
pinball loss at each quantile; and 90% interval coverage and mean interval
width from the 0.05/0.95 predictions. Also report aggregate results. Compare
LightGBM with both baselines using per-day paired variation (mean difference
and day-level spread/interval), or a day-block bootstrap with a pinned seed;
point estimates alone are insufficient. Enforce and report quantile ordering,
or count/order-correct predictions as appropriate without silently hiding
crossings.

For the labelled scenarios, apply the frozen clean-history model without
retuning. Report separately how often injected-event target observations fall
outside the predicted 90% interval and how often normal-case observations fall
outside (false exits), with denominators. This analysis is informational only;
it is not production evidence.

## Reproducibility and outputs

Save the selected configuration before the one-time test evaluation. Save a
JSON results file and a concise Markdown report, including seeds, environment,
data generator, exact split ranges/counts, validation tuning, one-time test
metrics, anomaly-interaction counts, and limitations. Explicitly state that
the data are synthetic, intervals reflect synthetic noise, and results are not
production evidence. Do not include absolute local paths, secrets, or database
contents in reports.
