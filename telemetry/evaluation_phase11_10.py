"""Phase 11.10 isolated evaluation of a calibration-guarded 15-minute signal."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
import json
import math
import statistics
import time
from typing import Any

from telemetry.bucket_analysis import (
    BASELINE_LOOKBACK_STEPS,
    BASELINE_MINIMUM_BUCKETS,
    DEFAULT_MINIMUM_COVERAGE,
    EXPECTED_SAMPLES_PER_BUCKET,
    PENDING_SPECIAL_SESSION_DATES,
)
from telemetry.evaluation_experimental_15m import (
    METRICS,
    ROOT,
    SEED_STREAMS,
    TRAINING_DAY_COUNT,
    BucketRecord,
    DecisionRecord,
    _build_references,
    _date_layout,
    _generate_buckets,
    _materialize_buckets,
    _method_metrics,
    _read_phase11_8,
    _remap_incidents,
    _scenario_templates,
    _trading_dates,
)
from telemetry.experimental_15m_v1 import (
    BucketEvidence,
    Metric,
    MetricReference,
    combined_detection,
    score_bucket_evidence,
)

REPORT_VERSION = "phase11_10_evaluation"
CALIBRATION_SEEDS = (21701, 21702)
DEVELOPMENT_SEEDS = (21711, 21712)
HOLDOUT_SEEDS = (21801, 21802)
NORMAL_CALIBRATION_DAY_COUNT = 20
NORMAL_HOLDOUT_STREAM = 4
CALIBRATION_START = date(2026, 1, 5)
DEVELOPMENT_START = date(2026, 3, 2)
HOLDOUT_START = date(2026, 5, 4)
PRIOR_PHASE11_9_RECORDED_FP_COUNT = 6
PRIOR_PHASE11_9_JSON = ROOT / "reports" / "phase11_9_experimental_15m_v1.json"
PRIOR_PHASE11_9_CONFIG = (
    ROOT / "reports" / "phase11_9_experimental_15m_v1_selected_config.json"
)


@dataclass(frozen=True)
class HistoricalBucket:
    data_origin: str
    trading_date: date
    session: str
    slot_start_local: str
    metric: Metric
    median: float | None
    is_trading_day: bool = True
    confirmed_anomalous: bool = False
    structural_invalid_count: int = 0
    duplicate_second_count: int = 0
    injected_sample_count: int = 0
    coverage_pct: float = 100.0
    valid_sample_count: int = EXPECTED_SAMPLES_PER_BUCKET
    prior_metric_anomaly: bool = False


def select_official_history(
    *,
    target: HistoricalBucket,
    metric: Metric,
    candidates: list[HistoricalBucket],
    calendar_dates: list[date],
) -> tuple[list[HistoricalBucket], int]:
    """Reproduce the official 7/14/28-day same-slot eligibility query."""
    target_is_eligible = (
        target.metric == metric
        and target.is_trading_day
        and target.trading_date.weekday() < 5
        and target.trading_date not in PENDING_SPECIAL_SESSION_DATES
        and target.coverage_pct >= DEFAULT_MINIMUM_COVERAGE * 100
        and target.structural_invalid_count == 0
        and target.duplicate_second_count == 0
        and target.valid_sample_count
        >= math.ceil(EXPECTED_SAMPLES_PER_BUCKET * DEFAULT_MINIMUM_COVERAGE)
        and target.median is not None
    )
    if not target_is_eligible:
        return [], 0
    candidate_dates = [
        value
        for value in calendar_dates
        if value < target.trading_date
        and value.weekday() < 5
        and value not in PENDING_SPECIAL_SESSION_DATES
    ][-max(BASELINE_LOOKBACK_STEPS) :]
    selected: list[HistoricalBucket] = []
    searched = 0
    minimum_valid_samples = math.ceil(
        EXPECTED_SAMPLES_PER_BUCKET * DEFAULT_MINIMUM_COVERAGE
    )
    for lookback in BASELINE_LOOKBACK_STEPS:
        searched = min(lookback, len(candidate_dates))
        allowed_dates = set(candidate_dates[-lookback:])
        eligible = [
            row
            for row in candidates
            if row.trading_date in allowed_dates
            and row.data_origin == target.data_origin
            and row.session == target.session
            and row.slot_start_local == target.slot_start_local
            and row.metric == metric
            and row.median is not None
            and row.is_trading_day
            and not row.confirmed_anomalous
            and row.structural_invalid_count == 0
            and row.duplicate_second_count == 0
            and row.injected_sample_count == 0
            and row.coverage_pct >= DEFAULT_MINIMUM_COVERAGE * 100
            and row.valid_sample_count >= minimum_valid_samples
            and not row.prior_metric_anomaly
        ]
        eligible.sort(key=lambda row: row.trading_date, reverse=True)
        selected = eligible[:BASELINE_MINIMUM_BUCKETS]
        if len(selected) >= BASELINE_MINIMUM_BUCKETS:
            break
    return selected, searched


def _calibration_layout(
    start: date,
) -> tuple[list[date], list[date], list[date]]:
    dates = _trading_dates(
        start, TRAINING_DAY_COUNT + NORMAL_CALIBRATION_DAY_COUNT
    )
    return (
        dates[:TRAINING_DAY_COUNT],
        dates[TRAINING_DAY_COUNT:],
        [],
    )


def _calibrate_candidate(
    calibration_layout: tuple[list[date], list[date], list[date]],
) -> tuple[dict[tuple[Metric, str], float], dict[tuple[Metric, str], int], dict[str, Any]]:
    training_dates, normal_dates, _ = calibration_layout
    maximum_scores: dict[tuple[Metric, str], float] = defaultdict(float)
    maximum_runs: dict[tuple[Metric, str], int] = defaultdict(int)
    counts: dict[tuple[Metric, str], int] = defaultdict(int)
    seed_details: dict[str, Any] = {}
    for seed in CALIBRATION_SEEDS:
        references = _build_references(seed=seed, training_dates=training_dates)
        seen_buckets = 0
        for bucket in _generate_buckets(
            seed=seed,
            stream=SEED_STREAMS["normal"],
            trading_dates=normal_dates,
        ):
            seen_buckets += 1
            evidence_by_metric: dict[Metric, BucketEvidence] = {
                metric: score_bucket_evidence(
                    metric,
                    bucket.values[metric],
                    references[(bucket.session, bucket.slot_start_local, metric)],
                )
                for metric in METRICS
            }
            for metric in METRICS:
                key = (metric, bucket.session)
                raw = combined_detection(
                    metric,
                    evidence_by_metric,
                    threshold=math.inf,
                )
                maximum_scores[key] = max(maximum_scores[key], raw.score)
                maximum_runs[key] = max(
                    maximum_runs[key],
                    evidence_by_metric[metric].longest_abnormal_run_seconds,
                )
                counts[key] += 1
        seed_details[str(seed)] = {
            "training_dates": [day.isoformat() for day in training_dates],
            "normal_calibration_dates": [day.isoformat() for day in normal_dates],
            "incident_days_used_for_calibration": 0,
            "normal_buckets": seen_buckets,
        }
    thresholds = {
        key: math.nextafter(score, math.inf) + 1e-9
        for key, score in maximum_scores.items()
    }
    minimum_runs = {
        key: maximum_runs[key] + 1
        for key in maximum_runs
    }
    details = {
        "seeds": seed_details,
        "total_normal_metric_decisions": sum(counts.values()),
        "selection_policy": (
            "For each metric/session, threshold is strictly above the maximum "
            "combined score across normal calibration controls. Minimum run "
            "is one second above the maximum calibration-normal run of "
            "samples exceeding the scorer's point-residual cutoff. No incident "
            "labels or incident buckets are read by this calibration function."
        ),
        "parameters_by_metric_session": {
            f"{metric}:{session}": {
                "score_threshold": thresholds[(metric, session)],
                "maximum_calibration_normal_score": maximum_scores[
                    (metric, session)
                ],
                "minimum_abnormal_run_seconds": minimum_runs[
                    (metric, session)
                ],
                "maximum_calibration_normal_run_seconds": maximum_runs[
                    (metric, session)
                ],
                "normal_metric_bucket_count": counts[(metric, session)],
            }
            for metric, session in sorted(
                thresholds, key=lambda value: (value[0], value[1])
            )
        },
    }
    return thresholds, minimum_runs, details


def _score_candidate_bucket(
    bucket: BucketRecord,
    references: dict[tuple[str, str, Metric], MetricReference],
    thresholds: dict[tuple[Metric, str], float],
    minimum_runs: dict[tuple[Metric, str], int],
) -> DecisionRecord:
    evidence: dict[Metric, BucketEvidence] = {
        metric: score_bucket_evidence(
            metric,
            bucket.values[metric],
            references[(bucket.session, bucket.slot_start_local, metric)],
        )
        for metric in METRICS
    }
    detections = {
        metric: combined_detection(
            metric,
            evidence,
            threshold=thresholds[(metric, bucket.session)],
            minimum_abnormal_run_seconds=minimum_runs[
                (metric, bucket.session)
            ],
        )
        for metric in METRICS
    }
    return DecisionRecord(bucket=bucket, detections={"candidate": detections})


def _evaluate_partition(
    *,
    seeds: tuple[int, ...],
    layout: tuple[list[date], list[date], list[date]],
    templates: list[dict[str, Any]],
    thresholds: dict[tuple[Metric, str], float],
    minimum_runs: dict[tuple[Metric, str], int],
) -> dict[str, Any]:
    training_dates, normal_dates, incident_dates = layout
    seed_results: dict[str, Any] = {}
    all_incident_cases: list[dict[str, Any]] = []
    for seed in seeds:
        references = _build_references(seed=seed, training_dates=training_dates)
        normal_buckets = _materialize_buckets(
            seed=seed,
            stream=NORMAL_HOLDOUT_STREAM,
            dates=normal_dates,
        )
        incidents = _remap_incidents(templates, seed, incident_dates)
        incident_buckets = _materialize_buckets(
            seed=seed,
            stream=SEED_STREAMS["incident"],
            dates=incident_dates,
            incidents=incidents,
        )
        normal_decisions = [
            _score_candidate_bucket(bucket, references, thresholds, minimum_runs)
            for bucket in normal_buckets
        ]
        incident_decisions = [
            _score_candidate_bucket(bucket, references, thresholds, minimum_runs)
            for bucket in incident_buckets
        ]
        result = _method_metrics(
            "candidate",
            incident_decisions,
            incidents,
            include_normal=normal_decisions,
        )
        seed_results[str(seed)] = result
        all_incident_cases.extend(result["incident_cases"])
    return {
        "per_seed": seed_results,
        "aggregate": _aggregate_metrics(seed_results),
        "date_layout": {
            "training": [day.isoformat() for day in training_dates],
            "normal_control": [day.isoformat() for day in normal_dates],
            "incidents": [day.isoformat() for day in incident_dates],
        },
        "incident_cases": all_incident_cases,
    }


def _aggregate_metrics(seed_results: dict[str, Any]) -> dict[str, Any]:
    rows = [
        row
        for result in seed_results.values()
        for row in result["incident_cases"]
    ]
    normal_decisions = sum(
        result["normal_control"]["metric_decisions"]
        for result in seed_results.values()
    )
    normal_fps = sum(
        result["normal_control"]["false_positives"]
        for result in seed_results.values()
    )
    transition_fps = sum(
        result["normal_control"]["transition_bucket_metric_false_positives"]
        for result in seed_results.values()
    )
    episodes = sum(
        result["normal_control"]["false_alert_episodes"]
        for result in seed_results.values()
    )
    sample_level = {
        key: sum(
            result["sample_level"][key] for result in seed_results.values()
        )
        for key in ("TP", "FP", "TN", "FN")
    }
    delays = [row["delay_min"] for row in rows if row["delay_min"] is not None]
    detected = sum(row["detected"] for row in rows)
    return {
        "incident_count": len(rows),
        "detected_incidents": detected,
        "missed_incidents": len(rows) - detected,
        "incident_recall": detected / len(rows) if rows else None,
        "normal_control_metric_decisions": normal_decisions,
        "normal_control_false_positives": normal_fps,
        "normal_control_false_positive_rate": (
            normal_fps / normal_decisions if normal_decisions else None
        ),
        "normal_control_false_alert_episodes": episodes,
        "session_transition_false_positives": transition_fps,
        "sample_level": {
            **sample_level,
            "precision": (
                sample_level["TP"] / (sample_level["TP"] + sample_level["FP"])
                if sample_level["TP"] + sample_level["FP"]
                else None
            ),
            "false_positive_rate": (
                sample_level["FP"] / (sample_level["FP"] + sample_level["TN"])
                if sample_level["FP"] + sample_level["TN"]
                else None
            ),
        },
        "median_detection_delay_min": (
            statistics.median(delays) if delays else None
        ),
        "mean_detection_delay_min": (
            statistics.mean(delays) if delays else None
        ),
        "strata": _strata(rows),
    }


def _strata(rows: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field in ("metric", "session", "direction", "magnitude", "duration_min"):
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            groups[str(row[field])].append(row)
        result[field] = {
            key: {
                "incidents": len(group),
                "detected": sum(row["detected"] for row in group),
                "recall": (
                    sum(row["detected"] for row in group) / len(group)
                    if group
                    else None
                ),
                "median_detection_delay_min": (
                    statistics.median(
                        [
                            row["delay_min"]
                            for row in group
                            if row["delay_min"] is not None
                        ]
                    )
                    if any(row["delay_min"] is not None for row in group)
                    else None
                ),
            }
            for key, group in groups.items()
        }
    return result


def _diagnose_phase11_9_false_positives() -> list[dict[str, Any]]:
    if not PRIOR_PHASE11_9_JSON.is_file():
        raise FileNotFoundError(f"Phase 11.9 results are required: {PRIOR_PHASE11_9_JSON}")
    prior_config = json.loads(
        PRIOR_PHASE11_9_CONFIG.read_text(encoding="utf-8")
    )
    threshold_config = prior_config["thresholds"]["combined_experimental"]
    thresholds = {
        (metric, session): value["threshold"]
        for key, value in threshold_config.items()
        for metric, session in [tuple(key.split(":"))]
    }
    diagnostics: list[dict[str, Any]] = []
    for seed in (21601, 21602):
        layout = _date_layout(date(2026, 10, 5))
        references = _build_references(seed=seed, training_dates=layout[0])
        buckets = _materialize_buckets(
            seed=seed,
            stream=SEED_STREAMS["normal"],
            dates=layout[1],
        )
        for bucket in buckets:
            evidence = {
                metric: score_bucket_evidence(
                    metric,
                    bucket.values[metric],
                    references[(bucket.session, bucket.slot_start_local, metric)],
                )
                for metric in METRICS
            }
            for metric in METRICS:
                key = (metric, bucket.session)
                detection = combined_detection(
                    metric, evidence, threshold=thresholds[key]
                )
                if detection.status == "NORMAL":
                    continue
                item = evidence[metric]
                diagnostics.append(
                    {
                        "seed": seed,
                        "date": bucket.trading_date.isoformat(),
                        "session": bucket.session,
                        "slot_start_local": bucket.slot_start_local,
                        "metric": metric,
                        "direction": detection.direction,
                        "score": detection.score,
                        "threshold": detection.threshold,
                        "score_over_threshold": detection.score
                        - detection.threshold,
                        "longest_abnormal_run_seconds": (
                            item.longest_abnormal_run_seconds
                        ),
                        "abnormal_sample_count": item.abnormal_sample_count,
                        "abnormal_interval_count": item.abnormal_interval_count,
                        "whole_bucket_mean_score": item.whole_bucket_mean_score,
                        "p95_residual_z": item.p95_residual_z,
                        "reason": detection.reason,
                        "post_hoc_cause": (
                            "Normal generated variability produced a scan score "
                            "above the 10-day calibration maximum. Residual "
                            "samples were intermittent, with no more than "
                            "two consecutive point-abnormal seconds; this is "
                            "consistent with short random workload excursions "
                            "rather than sustained shifts."
                        ),
                    }
                )
    if len(diagnostics) != PRIOR_PHASE11_9_RECORDED_FP_COUNT:
        raise ValueError(
            "Prior Phase 11.9 false-positive reconstruction did not match "
            f"the recorded six cases: found {len(diagnostics)}."
        )
    return diagnostics


def _phase11_8_replay_audit() -> dict[str, Any]:
    phase11 = _read_phase11_8()
    prior = json.loads(PRIOR_PHASE11_9_JSON.read_text(encoding="utf-8"))
    recorded = phase11["results"]["metric_bucket_detector"]["incident_cases"]
    replay = {
        row["incident_id"]: row
        for seed_result in prior["phase11_8_reference_protocol_replay"][
            "per_seed"
        ].values()
        for row in seed_result["official_median_mad_replay"]["incident_cases"]
    }
    disagreements = [
        {
            "incident_id": row["incident_id"],
            "recorded_official_detected": bool(row["detected"]),
            "fixed_reference_replay_detected": bool(
                replay[row["incident_id"]]["detected"]
            ),
            "metric": row["metric"],
            "session": row["session"],
            "slot_start_local": row["slot_start_local"],
            "duration_min": row["duration_min"],
        }
        for row in recorded
        if bool(row["detected"]) != bool(replay[row["incident_id"]]["detected"])
    ]
    baseline_versions: dict[tuple[int, str, str, str], set[tuple[float, float, int]]] = defaultdict(set)
    for row in recorded:
        first = row["overlap_decisions"][0]
        baseline_versions[
            (
                int(row["seed"]),
                row["session"],
                row["slot_start_local"],
                row["metric"],
            )
        ].add(
            (
                float(first["baseline_median"]),
                float(first["baseline_mad"]),
                int(first["selected_bucket_count"]),
            )
        )
    return {
        "recorded_incidents": len(recorded),
        "recorded_official_detected": sum(bool(row["detected"]) for row in recorded),
        "fixed_reference_replay_incidents": len(replay),
        "decision_disagreements": len(disagreements),
        "disagreement_cases": disagreements,
        "unique_seed_session_slot_metric_contexts": len(baseline_versions),
        "contexts_with_varying_recorded_baselines_across_incident_dates": sum(
            len(values) > 1 for values in baseline_versions.values()
        ),
        "official_source_baseline_rules": {
            "candidate_date_lookbacks": list(BASELINE_LOOKBACK_STEPS),
            "required_comparable_buckets": BASELINE_MINIMUM_BUCKETS,
            "same_data_origin_session_and_exact_slot": True,
            "requires_trading_day_and_target_eligibility": True,
            "excludes_confirmed_anomalies_structural_invalids_duplicates_injections": True,
            "minimum_coverage_pct": DEFAULT_MINIMUM_COVERAGE * 100,
            "minimum_metric_samples": math.ceil(
                EXPECTED_SAMPLES_PER_BUCKET * DEFAULT_MINIMUM_COVERAGE
            ),
            "excludes_prior_metric_anomaly_decisions": True,
        },
        "replay_limitations": (
            "The original Phase 11.8 disposable evaluation databases and runner "
            "are absent. The persisted validation report shows that 103 of 136 "
            "seed/session/slot/metric contexts had changing first-window "
            "baseline tuples across incident dates, consistent with rolling "
            "historical eligibility. The current replay held seven training "
            "values fixed and therefore was not equivalent. The full source "
            "eligibility and recent-date selection rules are implemented and "
            "unit-tested in this phase, but the original selected rows and "
            "their anomaly-exclusion history cannot be recovered exactly from "
            "the report. Consequently the 29 decision disagreements cannot be "
            "honestly claimed eliminated."
        ),
    }


def _assert_partition_isolation(
    calibration: tuple[list[date], list[date], list[date]],
    development: tuple[list[date], list[date], list[date]],
    holdout: tuple[list[date], list[date], list[date]],
) -> dict[str, Any]:
    partitions = {
        "calibration": set(calibration[0]) | set(calibration[1]),
        "development": set(development[0]) | set(development[1]) | set(development[2]),
        "holdout": set(holdout[0]) | set(holdout[1]) | set(holdout[2]),
    }
    overlaps = {
        f"{left}:{right}": sorted(
            day.isoformat() for day in partitions[left] & partitions[right]
        )
        for left, right in (
            ("calibration", "development"),
            ("calibration", "holdout"),
            ("development", "holdout"),
        )
    }
    if any(overlaps.values()):
        raise ValueError(f"Evaluation date partitions overlap: {overlaps}")
    seeds = {
        "calibration": set(CALIBRATION_SEEDS),
        "development": set(DEVELOPMENT_SEEDS),
        "holdout": set(HOLDOUT_SEEDS),
    }
    seed_overlaps = {
        f"{left}:{right}": sorted(seeds[left] & seeds[right])
        for left, right in (
            ("calibration", "development"),
            ("calibration", "holdout"),
            ("development", "holdout"),
        )
    }
    if any(seed_overlaps.values()):
        raise ValueError(f"Evaluation seed partitions overlap: {seed_overlaps}")
    return {
        "date_overlaps": overlaps,
        "seed_overlaps": seed_overlaps,
        "calibration_training_and_normal_controls_contain_no_incidents": True,
        "incident_labels_used_for_reference_construction": False,
        "incident_labels_used_for_threshold_or_run_gate_selection": False,
        "development_or_holdout_results_used_for_parameter_selection": False,
    }


def run_phase11_10() -> dict[str, Any]:
    started = time.perf_counter()
    calibration_layout = _calibration_layout(CALIBRATION_START)
    development_layout = _date_layout(DEVELOPMENT_START)
    holdout_layout = _date_layout(HOLDOUT_START)
    isolation = _assert_partition_isolation(
        calibration_layout, development_layout, holdout_layout
    )
    thresholds, minimum_runs, calibration_details = _calibrate_candidate(
        calibration_layout
    )
    templates_by_seed = _scenario_templates(_read_phase11_8())
    scenario_templates = templates_by_seed[min(templates_by_seed)]
    development = _evaluate_partition(
        seeds=DEVELOPMENT_SEEDS,
        layout=development_layout,
        templates=scenario_templates,
        thresholds=thresholds,
        minimum_runs=minimum_runs,
    )
    holdout = _evaluate_partition(
        seeds=HOLDOUT_SEEDS,
        layout=holdout_layout,
        templates=scenario_templates,
        thresholds=thresholds,
        minimum_runs=minimum_runs,
    )
    holdout_metrics = holdout["aggregate"]
    gates = {
        "incident_recall_at_least_80_pct": (
            holdout_metrics["incident_recall"] is not None
            and holdout_metrics["incident_recall"] >= 0.80
        ),
        "zero_normal_control_false_positives": (
            holdout_metrics["normal_control_false_positives"] == 0
        ),
        "zero_false_alert_episodes": (
            holdout_metrics["normal_control_false_alert_episodes"] == 0
        ),
        "zero_session_transition_false_positives": (
            holdout_metrics["session_transition_false_positives"] == 0
        ),
        "median_detection_delay_at_most_15_minutes": (
            holdout_metrics["median_detection_delay_min"] is not None
            and holdout_metrics["median_detection_delay_min"] <= 15
        ),
    }
    replay_audit = _phase11_8_replay_audit()
    candidate_passes_holdout = all(gates.values())
    evaluation_status = (
        "PASS"
        if candidate_passes_holdout
        and replay_audit["decision_disagreements"] == 0
        else "INCOMPLETE"
        if candidate_passes_holdout
        else "FAIL"
    )
    known_false_positives = _diagnose_phase11_9_false_positives()
    return {
        "phase": REPORT_VERSION,
        "status": evaluation_status,
        "integration_recommendation": (
            "Do not integrate. One or more predeclared acceptance criteria "
            "failed, and the original Phase 11.8 baseline replay remains "
            "unresolved."
            if not all(gates.values())
            else (
                "Candidate passed this synthetic holdout; integration still "
                "requires the Phase 11.8 replay discrepancy to be resolved "
                "and company approval."
            )
        ),
        "official_pipeline_modified": False,
        "official_api_worker_dashboard_or_database_modified": False,
        "database_writes_performed": False,
        "fresh_holdout_seeds": list(HOLDOUT_SEEDS),
        "calibration": {
            **calibration_details,
            "seeds": list(CALIBRATION_SEEDS),
            "training_and_normal_controls": {
                "training_days_per_seed": TRAINING_DAY_COUNT,
                "normal_calibration_days_per_seed": NORMAL_CALIBRATION_DAY_COUNT,
                "incident_days_used": 0,
            },
            "acceptance_gate_false_positives": 0,
        },
        "development": {
            "seeds": list(DEVELOPMENT_SEEDS),
            "results": development,
            "used_for_parameter_selection": False,
        },
        "untouched_unseen_seed_holdout": {
            "seeds": list(HOLDOUT_SEEDS),
            "results": holdout,
            "used_for_parameter_selection": False,
        },
        "holdout_acceptance_gates": gates,
        "candidate_passes_all_holdout_gates": candidate_passes_holdout,
        "phase11_8_replay_resolved": replay_audit["decision_disagreements"] == 0,
        "parameters": {
            f"{metric}:{session}": {
                "combined_score_threshold": thresholds[(metric, session)],
                "minimum_abnormal_run_seconds": minimum_runs[
                    (metric, session)
                ],
            }
            for metric, session in sorted(
                thresholds, key=lambda value: (value[0], value[1])
            )
        },
        "phase11_8_baseline_replay_audit": replay_audit,
        "phase11_9_false_positive_diagnosis": {
            "source": "Existing Phase 11.9 normal-control holdout, post-hoc diagnostics only",
            "used_for_tuning_or_selection": False,
            "false_positive_count": len(known_false_positives),
            "cases": known_false_positives,
        },
        "data_separation_audit": isolation,
        "protocol": {
            "candidate": "Combined experimental 15-minute within-bucket scan with calibrated persistence gate",
            "threshold_and_run_gate_selection": (
                "Calibration-normal controls only; no incident labels, "
                "development scores, or holdout scores used."
            ),
            "incident_definition": (
                "Correct-direction alert on any 15-minute bucket overlapping "
                "the incident; detection delay is completion of the first "
                "correct bucket minus incident start."
            ),
            "normal_false_positive_unit": "one metric decision per 15-minute bucket",
            "false_alert_episode_unit": (
                "consecutive same metric/session/direction false-positive "
                "decisions, grouped by the existing evaluation helper"
            ),
            "source_of_incident_templates": (
                "Phase 11.8 scenario dimensions only; each new incident's "
                "actual date, telemetry, detector decisions, and labels are "
                "generated independently for the new seed."
            ),
        },
        "runtime_seconds": round(time.perf_counter() - started, 3),
    }


def write_outputs(result: dict[str, Any]) -> None:
    json_path = ROOT / "reports" / f"{REPORT_VERSION}.json"
    markdown_path = ROOT / "reports" / f"{REPORT_VERSION}.md"
    config_path = ROOT / "reports" / f"{REPORT_VERSION}_selected_config.json"
    existing = [path for path in (json_path, markdown_path, config_path) if path.exists()]
    if existing:
        raise FileExistsError(
            "Refusing to overwrite Phase 11.10 output(s): "
            + ", ".join(str(path) for path in existing)
        )
    config = {
        "candidate": result["protocol"]["candidate"],
        "parameters": result["parameters"],
        "selected_from_calibration_normal_controls_only": True,
        "official_pipeline_modified": False,
        "eligible_for_integration": result["candidate_passes_all_holdout_gates"]
        and result["phase11_8_baseline_replay_audit"]["decision_disagreements"]
        == 0,
    }
    markdown_path.write_text(_render_report(result), encoding="utf-8")
    json_path.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    config_path.write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _render_report(result: dict[str, Any]) -> str:
    lines = [
        "# Phase 11.10 — Experimental Detector Reliability Evaluation",
        "",
        f"## Verdict: {result['status']} — Do not integrate",
        "",
        result["integration_recommendation"],
        "",
        "The official detector, API, worker, dashboard, configuration, and "
        "databases were not modified. The candidate remains experimental.",
        "",
        "## Phase 11.8 baseline-selection replay",
        "",
        f"- Recorded official incident decisions: "
        f"{result['phase11_8_baseline_replay_audit']['recorded_incidents']}.",
        f"- Fixed-reference replay disagreements: "
        f"{result['phase11_8_baseline_replay_audit']['decision_disagreements']}.",
        f"- Contexts with changing baseline tuples across incident dates: "
        f"{result['phase11_8_baseline_replay_audit']['contexts_with_varying_recorded_baselines_across_incident_dates']} / "
        f"{result['phase11_8_baseline_replay_audit']['unique_seed_session_slot_metric_contexts']}.",
        "",
        result["phase11_8_baseline_replay_audit"]["replay_limitations"],
        "",
        "The source-level eligibility/selection rules and their unit tests are "
        "included in the Phase 11.10 evaluator; matching the historical "
        "decisions still requires the missing original reference database or "
        "equivalent per-bucket history.",
        "",
        "## Phase 11.9 false-positive diagnosis",
        "",
        "These six old-holdout alerts were reconstructed for diagnosis only. "
        "They were not used to select the Phase 11.10 threshold or persistence "
        "gate.",
        "",
        "| Seed | Date | Session/slot (IST) | Metric | Score / threshold | "
        "Longest run | Abnormal samples | Intervals |",
        "|---:|---|---|---|---:|---:|---:|---:|",
    ]
    for case in result["phase11_9_false_positive_diagnosis"]["cases"]:
        lines.append(
            f"| {case['seed']} | {case['date']} | "
            f"{case['session']} {case['slot_start_local']} | "
            f"{case['metric'].upper()} {case['direction']} | "
            f"{case['score']:.4f} / {case['threshold']:.4f} | "
            f"{case['longest_abnormal_run_seconds']} s | "
            f"{case['abnormal_sample_count']} | "
            f"{case['abnormal_interval_count']} |"
        )
    lines.extend(
        [
            "",
            "Across these cases, normal synthetic variability crossed the "
            "threshold, with only 1–2 consecutive point-abnormal samples. "
            "This supports testing a persistence gate, but the old holdout "
            "was not used for parameter selection.",
            "",
            "## Calibration and separation",
            "",
            f"- Calibration seeds: {result['calibration']['seeds']}; "
            f"{result['calibration']['total_normal_metric_decisions']} normal "
            "metric decisions.",
            f"- Development seeds: {result['development']['seeds']}; results "
            "were not used to select parameters.",
            f"- Fresh holdout seeds: "
            f"{result['untouched_unseen_seed_holdout']['seeds']}; results were "
            "not used to select parameters.",
            "- All dates and seeds are non-overlapping across the Phase 11.10 "
            "partitions. Training/reference data and threshold/run-gate "
            "calibration contain no incidents.",
            "",
            "### Calibration parameters",
            "",
            "| Metric/session | Score threshold | Max normal run | Required run |",
            "|---|---:|---:|---:|",
        ]
    )
    for key, params in result["calibration"]["parameters_by_metric_session"].items():
        lines.append(
            f"| {key} | {params['score_threshold']:.4f} | "
            f"{params['maximum_calibration_normal_run_seconds']} s | "
            f"{params['minimum_abnormal_run_seconds']} s |"
        )
    lines.extend(
        [
            "",
            "## Evaluation results",
            "",
            "| Partition | Recall | Detected / total | Normal FPs / decisions | "
            "FPR | False-alert episodes | Transition FPs | Sample precision | "
            "Sample FPR | Median delay |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for label, partition in (
        ("Development (diagnostic)", result["development"]["results"]),
        ("Untouched holdout", result["untouched_unseen_seed_holdout"]["results"]),
    ):
        metrics = partition["aggregate"]
        lines.append(
            f"| {label} | {metrics['incident_recall']:.1%} | "
            f"{metrics['detected_incidents']}/{metrics['incident_count']} | "
            f"{metrics['normal_control_false_positives']} / "
            f"{metrics['normal_control_metric_decisions']} | "
            f"{metrics['normal_control_false_positive_rate']:.3%} | "
            f"{metrics['normal_control_false_alert_episodes']} | "
            f"{metrics['session_transition_false_positives']} | "
            f"{metrics['sample_level']['precision']:.1%} | "
            f"{metrics['sample_level']['false_positive_rate']:.3%} | "
            f"{metrics['median_detection_delay_min']} min |"
        )
    lines.extend(
        [
            "",
            "### Acceptance gates",
            "",
        ]
    )
    for gate, passed in result["holdout_acceptance_gates"].items():
        lines.append(f"- {'PASS' if passed else 'FAIL'}: `{gate}`.")
    lines.extend(
        [
            "",
            "Do not claim the 80% recall target unless every holdout acceptance "
            "gate passes. No holdout result was used to retune this experiment.",
            "",
            "## Limitations and recommendation",
            "",
            "- Evaluation uses the project synthetic generator and 2026 market "
            "calendar, not production exchange telemetry.",
            "- The Phase 11.8 original disposable database is absent, so the 29 "
            "historical decision disagreements remain unresolved.",
            "- The candidate is not integrated into the official pipeline.",
            "- Integration is not recommended unless the missing historical "
            "baseline replay is resolved and an independently locked holdout "
            "passes all acceptance gates.",
            "",
            "Machine-readable per-incident and per-seed results are in "
            f"`{REPORT_VERSION}.json`; calibration settings are in "
            f"`{REPORT_VERSION}_selected_config.json`.",
            "",
        ]
    )
    return "\n".join(lines)


if __name__ == "__main__":
    result = run_phase11_10()
    write_outputs(result)
    print(
        json.dumps(
            {
                "status": result["status"],
                "holdout_acceptance_gates": result["holdout_acceptance_gates"],
                "holdout_metrics": result["untouched_unseen_seed_holdout"][
                    "results"
                ]["aggregate"],
                "output_files": [
                    str(ROOT / "reports" / f"{REPORT_VERSION}.md"),
                    str(ROOT / "reports" / f"{REPORT_VERSION}.json"),
                    str(ROOT / "reports" / f"{REPORT_VERSION}_selected_config.json"),
                ],
            },
            indent=2,
            sort_keys=True,
        )
    )
