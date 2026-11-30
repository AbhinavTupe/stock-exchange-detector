# Phase 11.8 — Reliability Findings and Recommendations

## Decision

**FAIL for the 98% incident-recall target on this evaluation.** The frozen official metric detector detected 246/612 incidents (40.2%; 95% Wilson CI 36.4%–44.1%). The CPU-only official path detected 84/204 CPU incidents (41.2%; 95% Wilson CI 34.6%–48.0%). Neither result supports a 98% claim.

The controlled results are synthetic and limited; they are not a production-generalization estimate. However, the low recall is consistent and large enough that the current reliability target cannot be accepted on the available evidence.

## Evidence-ranked recommendations

### P0 — Preserve and explicitly scope the official 15-minute detector

**Problem:** The official detector missed every 1- and 3-minute incident and 107/108 five-minute incidents. It summarizes a 15-minute target bucket with a median, so brief anomalies are diluted by unaffected samples.

**Recommendation:** Retain the official decision as a 15-minute sustained-deviation signal, but do not describe it as reliable for short-lived anomalies. Evaluate the existing five-minute early-warning path as a separate complementary signal in a future controlled phase; do not merge its results into official 15-minute recall or change the official decision based on early warnings without approval.

**Expected benefit:** Makes the detector's demonstrated coverage boundary explicit and provides a focused path to study short-lived events.

**Risks and complexity:** Combining warning and confirmed outcomes may increase duplicate alerts and alter API/dashboard semantics. A separate evaluation is low-to-moderate complexity; changing the official alert contract is higher risk.

**Approval:** Company approval is required before changing frozen aggregation or official alert semantics. No such change is recommended or implemented here.

### P0 — Investigate misses despite ready baselines before changing scoring

**Problem:** 320 missed incidents had `BASELINE_READY` for every overlapping window, but all those windows remained NORMAL. Another 45 misses were WARMING_UP throughout, and one miss had mixed readiness.

**Recommendation:** Audit why the affected target medians did not reach the existing frozen score threshold, with special attention to short-duration dilution, mild deviations, and the 46 incidents with at least one non-ready window. If desired, analyze the recorded scores offline by scenario against the frozen threshold; do not tune on this holdout.

**Expected benefit:** Separates aggregation limitations from baseline availability and sensitivity issues without guessing at a fix.

**Risks and complexity:** The result may confirm that the frozen 15-minute decision is not intended to detect the tested short-duration cases. Root-cause analysis is low complexity; changing readiness or thresholds is behavior-changing.

**Approval:** Company approval is required before changing baseline eligibility, readiness, thresholds, scale floors, or scoring formulas. Preserve all frozen settings pending a new pre-registered evaluation.

### P1 — Measure repeated alert decisions and decide whether event grouping is needed

**Problem:** 138 of the 246 detected incidents had multiple flagged 15-minute metric decisions (242 additional flagged windows). The official pipeline stores decisions, not a distinct alert-event entity.

**Recommendation:** In a future evaluation, measure incident-level alert grouping, duplicate notification behavior, and whether event-level deduplication is needed. Keep this separate from detector scoring.

**Expected benefit:** Prevents repeated bucket decisions from being misreported as distinct incidents or user-facing alerts.

**Risks and complexity:** Event grouping can hide a renewed or prolonged issue if a grouping rule is too broad. Implementing it may affect persistence and UI/API expectations.

**Approval:** Company approval is required for new persisted events, deduplication behavior, or changes to API/dashboard alert semantics.

### P2 — Broaden independent validation

**Problem:** The evaluation uses two random seeds, 20 normal-control seed-days, the project-supplied calendar, and a synthetic generator. Its Wilson intervals do not account for clustered days/seeds.

**Recommendation:** Before asserting general reliability, run a separately designed evaluation with more independent seeds/dates, longer normal controls, externally verified market-calendar coverage, and representative real or independently validated reference telemetry. Keep the holdout locked and report clustered uncertainty as well as binomial intervals.

**Expected benefit:** More defensible estimates of normal false-alert rate, session variation, and generalization.

**Risks and complexity:** More data and runtime; real telemetry may require approvals and privacy controls. No new infrastructure is required for a larger disposable synthetic run.

**Approval:** Required if real data access or any change to frozen detector behavior is proposed.

## Acceptance criteria for a follow-up

1. Pre-register incident matching, false-alert event grouping, session/duration/magnitude coverage, and the primary recall criterion before accessing the locked holdout.
2. Keep calibration, normal controls, and holdout labels separated; do not include labels in detector inputs.
3. Use the actual official pipeline and preserve frozen rules unless a behavior change is approved and versioned.
4. Report incident-level and 15-minute-window confusion matrices separately, with metric/session/direction/duration/magnitude strata, readiness, detection delay, duplicate decisions, and confidence intervals.
5. Demonstrate any proposed change on a new independent holdout; this Phase 11.8 holdout is not a tuning set.
6. Do not claim 98% recall unless a future independent evaluation demonstrates it with stated uncertainty and acceptable false-positive and delay results.

## Final recommendation

**Do not accept the detector as meeting the 98% recall goal.** Keep the frozen official 15-minute path unchanged for now, treat short-duration sensitivity and non-ready affected buckets as demonstrated gaps, and require company approval for any change to aggregation, scoring, thresholds, scale floors, readiness, baseline eligibility, or official alert semantics. No detector change is made in Phase 11.8.
