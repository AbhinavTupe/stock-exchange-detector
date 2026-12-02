# Forecasting experiment: review notes

- Experimental only; not wired to detection or the dashboard. Phase 11.18 stays the detector.
- Leakage and split order checked in code. Train 1-14 Jun, validation 16-21 Jun, test 23-28 Jun, with full-day gaps.
- LightGBM beats the rolling baseline in all five session phases (CPU MAE). Aggregate TPS error is flattered by quiet off-session and weekend data; quote trading-hours phases separately. Closing-phase TPS is about 15% better, not 37%.
- Scenario interaction results are NOT valid evidence: scenarios come from the Phase 11.18 generator, whose baseline levels differ from the reference_v2 history the model trained on. The high false exits and quantile crossings reflect that mismatch.
- Only about 6 test days, so bootstrap intervals understate uncertainty.
- Report interval fields for point baselines were relabelled not applicable after the test run; metrics were unchanged.
- Synthetic data only; not production evidence.
