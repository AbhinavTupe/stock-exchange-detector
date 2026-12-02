# Scenario evaluation: review notes

- Defaults are unchanged. These results do not justify changing them.
- All 45 settings had zero validation false-alarm episodes, so the false-alarm limit excluded none.
- Normal cases (validation and test, 30s windows): longest abnormal run 3s; maximum score 2.63. The grid minimums were 5s and 3.0.
- Test detections, current vs selected: mild 0/30 vs 8/30; strong 21/30 vs 27/30.
- All six 1-second spikes cannot meet persistence of 5s or more.
- The selected setting is at the lowest edge of all three grid values.
- Event matching ignores HIGH/LOW direction. This did not affect the selected or current test detections.
- The parity test covers window scoring, not the full live process.
- The single commit does not prove that protocol and selection were saved before testing.
- Synthetic data only. Further tuning needs harder normal cases and new validation and test data.
