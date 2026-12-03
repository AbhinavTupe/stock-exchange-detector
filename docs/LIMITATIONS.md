# Limitations

- **Synthetic application stream:** the built-in generator produces synthetic
  telemetry labeled `NSE_SIM`; it is not NSE or exchange telemetry. Synthetic
  scenario results do not establish production performance
  ([Phase 11.18 scenario evaluation](../reports/phase11_18_scenario_evaluation_20261201.md)).
- **NAB is not NSE:** the real-data evaluation uses CPU-only NAB series, not
  stock-exchange workloads. Current defaults measured 0.574 false-alarm
  episodes/hour and the scenario-selected setting 0.639; both detected 8/13
  labeled windows. The report calls these descriptive, not acceptance results
  ([Phase 11.18 real-data evaluation](../reports/phase11_18_real_data_eval_20261203.md)).
- **False alarms remain material:** the NAB result is roughly 0.6
  false-alarm episodes/hour. The separate held-out false-alarm study did not
  meet its pre-registered false-alarm-minutes reduction criterion and reported
  synthetic miss and delay regressions
  ([held-out study](../reports/false_alarm_reduction_held_out_20261203.md)).
- **SQLite is authoritative:** SQLite commits first. Optional PostgreSQL is
  asynchronous write-through/mirroring and can lag; it is not the primary
  source of truth. PostgreSQL read mode supports only selected API routes, and
  read failures return an API error rather than falling back to SQLite
  ([PostgreSQL write-through design](POSTGRESQL_PRIMARY_DESIGN.md),
  [Stage 1 copy](POSTGRESQL_STAGE1_COPY.md)).
- **Deletes are not mirrored:** PostgreSQL upserts and backfills do not remove
  PostgreSQL-only rows. Reconciliation may be needed after deletes
  ([PostgreSQL cutover](POSTGRESQL_CUTOVER.md)).
- **Labels are noisy:** NAB labels may omit anomalies or include normal
  behavior; the evaluation also forward-fills coarse observations and uses
  pseudo-slots rather than market sessions
  ([Phase 11.18 real-data evaluation](../reports/phase11_18_real_data_eval_20261203.md)).
- **Forecasting is experimental:** the forecasting experiment is isolated and
  synthetic; it is not integrated into application behavior or calibrated
  production uncertainty
  ([forecasting results](../reports/forecasting_experiment_results_20261202.md)).
- **Minute-chart browser evidence is limited:** the captured browser check is
  fixture-only, with desktop and mobile viewport screenshots; it is not broad
  browser/device validation
  ([desktop fixture](../reports/browser_check/minute_charts_1280x800.png),
  [mobile fixture](../reports/browser_check/minute_charts_390x800.png)).
- **Elasticsearch/Kibana are not integrated:** the earlier report explicitly
  records that this work had not begun
  ([Phase 11.2 validation report](../reports/phase11_2_validation_report.md)).

The project is an experimental demonstration, not production monitoring or a
claim of real-world detection accuracy. See also the
[Phase 11.18 final evaluation](../reports/phase11_18_final_evaluation.md).
