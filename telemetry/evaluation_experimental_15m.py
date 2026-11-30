"""Reproducible offline evaluation for experimental_15m_v1."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
import math
from pathlib import Path
import random
import statistics
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from telemetry.bucket_analysis import trading_bucket_starts, classify_session_bucket
from telemetry.bucket_scoring import (
    DEFAULT_METRIC_CONFIGS,
    score_metric_bucket,
)
from telemetry.config import parse_market_sessions
from telemetry.experimental_15m_v1 import (
    BucketEvidence,
    Detection,
    Metric,
    MetricReference,
    build_metric_reference,
    combined_detection,
    multi_signal_detection,
    score_bucket_evidence,
    within_bucket_detection,
)
from telemetry.generator import generate_sample
from telemetry.market_calendar_2026 import market_calendar_2026_dates

ROOT = Path(__file__).resolve().parents[1]
PHASE_11_8_REPORT = ROOT / "reports" / "phase11_8_validation.json"
REPORT_VERSION = "phase11_9_experimental_15m_v1"
METRICS: tuple[Metric, ...] = ("cpu", "ram", "tps")
METHODS = (
    "official_median_mad_replay",
    "within_bucket_evidence",
    "multi_signal_only",
    "session_baseline_only",
    "combined_experimental",
)
INDIA = ZoneInfo("Asia/Kolkata")
SESSIONS = parse_market_sessions("09:15-15:30")
TRAINING_DAY_COUNT = 14
NORMAL_DAY_COUNT = 10
INCIDENT_DAY_COUNT = 15
SEED_STREAMS = {"training": 1, "normal": 2, "incident": 3}
THRESHOLD_EPSILON = 1e-9
OFFICIAL_BASELINE_RESULTS = {
    "incidents": 612,
    "detected": 246,
    "missed": 366,
    "incident_recall": 246 / 612,
    "false_alert_episodes": 0,
    "normal_control_metric_decisions": 1500,
    "normal_control_false_positives": 0,
}


@dataclass(frozen=True)
class Incident:
    incident_id: str
    seed: int
    trading_date: date
    metric: Metric
    session: str
    slot_start_local: str
    direction: str
    magnitude: str
    duration_minutes: int
    magnitude_value: float
    phase11_8_target_median: float | None = None

    @property
    def start_utc(self) -> datetime:
        hour, minute = (int(value) for value in self.slot_start_local.split(":"))
        local = datetime.combine(
            self.trading_date, time(hour, minute), tzinfo=INDIA
        )
        return local.astimezone(timezone.utc)

    @property
    def end_utc(self) -> datetime:
        return self.start_utc + timedelta(minutes=self.duration_minutes)


@dataclass(frozen=True)
class BucketRecord:
    trading_date: date
    session: str
    slot_start_local: str
    bucket_start_utc: datetime
    values: dict[Metric, tuple[float, ...]]

    @property
    def is_session_start(self) -> bool:
        return (
            self.slot_start_local == "09:15"
            or self.slot_start_local == "10:00"
            or self.slot_start_local == "14:30"
        )


@dataclass(frozen=True)
class DecisionRecord:
    bucket: BucketRecord
    detections: dict[str, dict[Metric, Detection]]


def _read_phase11_8() -> dict[str, Any]:
    if not PHASE_11_8_REPORT.is_file():
        raise FileNotFoundError(
            f"Phase 11.8 reference evidence is required: {PHASE_11_8_REPORT}"
        )
    return json.loads(PHASE_11_8_REPORT.read_text(encoding="utf-8"))


def _scenario_templates(report: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    cases = report["results"]["metric_bucket_detector"]["incident_cases"]
    magnitude_definitions = report["dataset"]["magnitude_definition"]
    by_seed: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in cases:
        by_seed[int(row["seed"])].append(row)
    templates: dict[int, list[dict[str, Any]]] = {}
    for seed, rows in by_seed.items():
        templates[seed] = []
        for row in rows:
            metric = row["metric"]
            magnitude_value = magnitude_definitions[metric][row["magnitude"]]
            templates[seed].append(
                {
                    "original_date": date.fromisoformat(row["date"]),
                    "original_seed": seed,
                    "metric": metric,
                    "session": row["session"],
                    "slot_start_local": row["slot_start_local"],
                    "direction": row["direction"],
                    "magnitude": row["magnitude"],
                    "duration_minutes": int(row["duration_min"]),
                    "magnitude_value": float(magnitude_value),
                    "reference_median": row["first_window_target_median"],
                }
            )
    return templates


def _remap_incidents(
    templates: list[dict[str, Any]],
    seed: int,
    target_dates: list[date],
) -> list[Incident]:
    original_dates = sorted({row["original_date"] for row in templates})
    if len(original_dates) != INCIDENT_DAY_COUNT or len(target_dates) != INCIDENT_DAY_COUNT:
        raise ValueError("Incident schedule must span exactly 15 trading dates.")
    date_mapping = dict(zip(original_dates, target_dates))
    incidents: list[Incident] = []
    for row in templates:
        day = date_mapping[row["original_date"]]
        incident_id = (
            f"{seed}-{day.isoformat()}-{row['metric']}-"
            f"{row['slot_start_local'].replace(':', '')}-{row['direction']}-"
            f"{row['magnitude']}-{row['duration_minutes']}m"
        )
        incidents.append(
            Incident(
                incident_id=incident_id,
                seed=seed,
                trading_date=day,
                metric=row["metric"],
                session=row["session"],
                slot_start_local=row["slot_start_local"],
                direction=row["direction"],
                magnitude=row["magnitude"],
                duration_minutes=row["duration_minutes"],
                magnitude_value=row["magnitude_value"],
                phase11_8_target_median=(
                    float(row["reference_median"])
                    if seed == row["original_seed"]
                    and day == row["original_date"]
                    else None
                ),
            )
        )
    return incidents


def _trading_dates(start: date, count: int) -> list[date]:
    calendar = market_calendar_2026_dates()
    dates = [
        day
        for day, is_trading in calendar.items()
        if day >= start and is_trading
    ]
    if len(dates) < count:
        raise ValueError(f"Only {len(dates)} trading dates remain after {start}.")
    return dates[:count]


def _date_layout(start: date) -> tuple[list[date], list[date], list[date]]:
    dates = _trading_dates(
        start, TRAINING_DAY_COUNT + NORMAL_DAY_COUNT + INCIDENT_DAY_COUNT
    )
    return (
        dates[:TRAINING_DAY_COUNT],
        dates[TRAINING_DAY_COUNT : TRAINING_DAY_COUNT + NORMAL_DAY_COUNT],
        dates[TRAINING_DAY_COUNT + NORMAL_DAY_COUNT :],
    )


def _incidents_by_slot(
    incidents: Iterable[Incident],
) -> dict[tuple[date, str], list[Incident]]:
    by_slot: dict[tuple[date, str], list[Incident]] = defaultdict(list)
    for incident in incidents:
        by_slot[(incident.trading_date, incident.slot_start_local)].append(
            incident
        )
    return by_slot


def _apply_incident(
    values: dict[Metric, float],
    incidents: list[Incident],
    seconds_from_bucket_start: int,
) -> None:
    for incident in incidents:
        if seconds_from_bucket_start >= incident.duration_minutes * 60:
            continue
        sign = 1.0 if incident.direction == "HIGH" else -1.0
        metric = incident.metric
        if metric in ("cpu", "ram"):
            values[metric] = min(
                100.0,
                max(0.0, values[metric] + sign * incident.magnitude_value),
            )
        else:
            values[metric] = min(
                10000.0,
                max(
                    0.0,
                    round(values[metric] * (1.0 + sign * incident.magnitude_value)),
                ),
            )


def _generate_buckets(
    *,
    seed: int,
    stream: int,
    trading_dates: list[date],
    incidents: list[Incident] = (),
) -> Iterable[BucketRecord]:
    rng = random.Random(seed * 100 + stream)
    active_incidents = _incidents_by_slot(incidents)
    for day in trading_dates:
        for bucket_start in trading_bucket_starts(day):
            identity = classify_session_bucket(bucket_start)
            if identity is None:
                raise ValueError(f"Unexpected non-session bucket {bucket_start}.")
            incident_rows = active_incidents.get(
                (day, identity.slot_start_local), []
            )
            samples: dict[Metric, list[float]] = {
                metric: [] for metric in METRICS
            }
            for offset in range(900):
                sample = generate_sample(
                    bucket_start + timedelta(seconds=offset),
                    SESSIONS,
                    rng=rng,
                )
                values: dict[Metric, float] = {
                    "cpu": sample.cpu_utilization_pct,
                    "ram": sample.ram_utilization_pct,
                    "tps": float(sample.transaction_throughput_tps),
                }
                if incident_rows:
                    _apply_incident(values, incident_rows, offset)
                for metric in METRICS:
                    samples[metric].append(values[metric])
            yield BucketRecord(
                trading_date=day,
                session=identity.session_phase,
                slot_start_local=identity.slot_start_local,
                bucket_start_utc=bucket_start,
                values={metric: tuple(samples[metric]) for metric in METRICS},
            )


def _build_references(
    *,
    seed: int,
    training_dates: list[date],
) -> dict[tuple[str, str, Metric], MetricReference]:
    by_slot: dict[
        tuple[str, str, Metric], list[tuple[float, ...]]
    ] = defaultdict(list)
    for bucket in _generate_buckets(
        seed=seed,
        stream=SEED_STREAMS["training"],
        trading_dates=training_dates,
    ):
        for metric in METRICS:
            by_slot[(bucket.session, bucket.slot_start_local, metric)].append(
                bucket.values[metric]
            )
    return {
        key: build_metric_reference(key[2], values)
        for key, values in by_slot.items()
    }


def _official_median_detection(
    metric: Metric,
    target: tuple[float, ...],
    reference: MetricReference,
    *,
    use_all_reference_buckets: bool = False,
) -> Detection:
    config = DEFAULT_METRIC_CONFIGS[metric]
    target_median = statistics.median(target)
    history = (
        reference.bucket_medians
        if use_all_reference_buckets
        else reference.bucket_medians[-7:]
    )
    scored = score_metric_bucket(
        [target_median],
        list(history),
        readiness_state="BASELINE_READY",
        config=config,
    )
    direction = (
        "HIGH"
        if scored.status == "HIGH_ANOMALY"
        else "LOW"
        if scored.status == "LOW_ANOMALY"
        else (
            "HIGH"
            if (target_median - reference.bucket_median) >= 0
            else "LOW"
        )
    )
    return Detection(
        metric=metric,
        direction=direction,
        score=float(scored.score or 0.0),
        threshold=config.score_threshold,
        status=scored.status
        if scored.status in ("NORMAL", "HIGH_ANOMALY", "LOW_ANOMALY")
        else "NORMAL",
        reason=scored.reason,
    )


def _score_bucket(
    bucket: BucketRecord,
    references: dict[tuple[str, str, Metric], MetricReference],
    thresholds: dict[str, dict[tuple[Metric, str], float]] | None = None,
) -> DecisionRecord:
    evidence: dict[Metric, BucketEvidence] = {}
    refs: dict[Metric, MetricReference] = {}
    official: dict[Metric, Detection] = {}
    for metric in METRICS:
        key = (bucket.session, bucket.slot_start_local, metric)
        reference = references[key]
        refs[metric] = reference
        evidence[metric] = score_bucket_evidence(
            metric, bucket.values[metric], reference
        )
        official[metric] = _official_median_detection(
            metric, bucket.values[metric], reference
        )
    detections: dict[str, dict[Metric, Detection]] = {
        "official_median_mad_replay": official,
    }
    if thresholds is not None:
        modes = {
            "within_bucket_evidence": within_bucket_detection,
            "multi_signal_only": multi_signal_detection,
            "combined_experimental": combined_detection,
        }
        for method, scorer in modes.items():
            detections[method] = {
                metric: scorer(
                    evidence[metric],
                    threshold=thresholds[method][(metric, bucket.session)],
                )
                if method == "within_bucket_evidence"
                else scorer(
                    metric,
                    evidence,
                    threshold=thresholds[method][(metric, bucket.session)],
                )
                for metric in METRICS
            }
        detections["session_baseline_only"] = {
            metric: _official_median_detection(
                metric,
                bucket.values[metric],
                refs[metric],
                use_all_reference_buckets=True,
            )
            for metric in METRICS
        }
    return DecisionRecord(bucket=bucket, detections=detections)


def _candidate_scores_for_normal(
    *,
    seed: int,
    references: dict[tuple[str, str, Metric], MetricReference],
    normal_dates: list[date],
) -> dict[str, dict[tuple[Metric, str], list[float]]]:
    scores: dict[str, dict[tuple[Metric, str], list[float]]] = {
        method: defaultdict(list)
        for method in (
            "within_bucket_evidence",
            "multi_signal_only",
            "combined_experimental",
        )
    }
    for bucket in _generate_buckets(
        seed=seed,
        stream=SEED_STREAMS["normal"],
        trading_dates=normal_dates,
    ):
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
            scores["within_bucket_evidence"][key].append(
                evidence[metric].scan_score
            )
            scores["multi_signal_only"][key].append(
                multi_signal_detection(
                    metric, evidence, threshold=math.inf
                ).score
            )
            scores["combined_experimental"][key].append(
                combined_detection(
                    metric, evidence, threshold=math.inf
                ).score
            )
    return scores


def _calibrate_thresholds(
    normal_scores: list[
        dict[str, dict[tuple[Metric, str], list[float]]]
    ],
) -> tuple[dict[str, dict[tuple[Metric, str], float]], dict[str, Any]]:
    methods = (
        "within_bucket_evidence",
        "multi_signal_only",
        "combined_experimental",
    )
    maxima: dict[str, dict[tuple[Metric, str], float]] = {
        method: defaultdict(float) for method in methods
    }
    counts: dict[str, dict[str, int]] = {method: {} for method in methods}
    for result in normal_scores:
        for method in methods:
            for key, values in result[method].items():
                maxima[method][key] = max(maxima[method][key], max(values))
                counts[method][f"{key[0]}:{key[1]}"] = (
                    counts[method].get(f"{key[0]}:{key[1]}", 0) + len(values)
                )
    thresholds: dict[str, dict[tuple[Metric, str], float]] = {}
    report: dict[str, Any] = {}
    for method in methods:
        thresholds[method] = {
            key: math.nextafter(value, math.inf) + THRESHOLD_EPSILON
            for key, value in maxima[method].items()
        }
        report[method] = {
            f"{metric}:{session}": {
                "threshold": thresholds[method][(metric, session)],
                "maximum_calibration_normal_score": maxima[method][
                    (metric, session)
                ],
                "normal_metric_bucket_count": counts[method][
                    f"{metric}:{session}"
                ],
                "selection_rule": (
                    "smallest threshold strictly above all calibration normal "
                    "scores; no incident labels used"
                ),
            }
            for metric, session in sorted(
                thresholds[method], key=lambda item: (item[0], item[1])
            )
        }
    return thresholds, report


def _event_overlaps(
    incident: Incident, bucket: BucketRecord
) -> bool:
    bucket_end = bucket.bucket_start_utc + timedelta(minutes=15)
    return incident.start_utc < bucket_end and incident.end_utc > bucket.bucket_start_utc


def _label_map(
    incidents: list[Incident], buckets: list[BucketRecord]
) -> dict[tuple[date, str, Metric], list[Incident]]:
    labels: dict[tuple[date, str, Metric], list[Incident]] = defaultdict(list)
    for bucket in buckets:
        for incident in incidents:
            if _event_overlaps(incident, bucket):
                labels[
                    (bucket.trading_date, bucket.slot_start_local, incident.metric)
                ].append(incident)
    return labels


def _episode_count(flags: list[tuple[BucketRecord, Metric, str]]) -> int:
    ordered = sorted(
        flags,
        key=lambda item: (
            item[0].trading_date,
            item[0].bucket_start_utc,
            item[1],
            item[2],
        ),
    )
    episodes = 0
    previous: dict[tuple[date, Metric, str, str], datetime] = {}
    for bucket, metric, direction in ordered:
        key = (bucket.trading_date, metric, bucket.session, direction)
        if previous.get(key) != bucket.bucket_start_utc:
            episodes += 1
        previous[key] = bucket.bucket_start_utc + timedelta(minutes=15)
    return episodes


def _method_metrics(
    method: str,
    decisions: list[DecisionRecord],
    incidents: list[Incident],
    *,
    include_normal: list[DecisionRecord] = (),
) -> dict[str, Any]:
    incident_buckets = decisions
    labels = _label_map(incidents, [row.bucket for row in incident_buckets])
    normal_flags: list[tuple[BucketRecord, Metric, str]] = []
    normal_fp_by_metric = {metric: 0 for metric in METRICS}
    transition_fps = 0
    sample_tp = sample_fp = sample_tn = sample_fn = 0
    for record in include_normal:
        for metric in METRICS:
            detection = record.detections[method][metric]
            if detection.status != "NORMAL":
                normal_flags.append(
                    (record.bucket, metric, detection.direction)
                )
                normal_fp_by_metric[metric] += 1
                if record.bucket.is_session_start:
                    transition_fps += 1
            else:
                sample_tn += 1
            if detection.status != "NORMAL":
                sample_fp += 1

    for record in incident_buckets:
        for metric in METRICS:
            detection = record.detections[method][metric]
            key = (
                record.bucket.trading_date,
                record.bucket.slot_start_local,
                metric,
            )
            matching_incidents = labels.get(key, [])
            if not matching_incidents:
                if detection.status == "NORMAL":
                    sample_tn += 1
                else:
                    sample_fp += 1
            elif detection.status == "NORMAL":
                sample_fn += 1
            elif any(
                detection.direction == incident.direction
                for incident in matching_incidents
            ):
                sample_tp += 1
            else:
                sample_fp += 1
                sample_fn += 1

    case_results: list[dict[str, Any]] = []
    for incident in incidents:
        overlaps = [
            row
            for row in incident_buckets
            if row.bucket.session == incident.session
            and _event_overlaps(incident, row.bucket)
        ]
        overlaps.sort(key=lambda row: row.bucket.bucket_start_utc)
        correct = [
            row
            for row in overlaps
            if row.detections[method][incident.metric].status
            == f"{incident.direction}_ANOMALY"
        ]
        any_flags = [
            row
            for row in overlaps
            if row.detections[method][incident.metric].status != "NORMAL"
        ]
        first = correct[0] if correct else None
        delay = (
            (
                first.bucket.bucket_start_utc
                + timedelta(minutes=15)
                - incident.start_utc
            ).total_seconds()
            / 60
            if first is not None
            else None
        )
        case_results.append(
            {
                "incident_id": incident.incident_id,
                "seed": incident.seed,
                "date": incident.trading_date.isoformat(),
                "metric": incident.metric,
                "session": incident.session,
                "direction": incident.direction,
                "magnitude": incident.magnitude,
                "duration_min": incident.duration_minutes,
                "detected": first is not None,
                "wrong_direction_only": bool(any_flags) and first is None,
                "delay_min": delay,
                "readiness_state": "BASELINE_READY",
                "overlap_bucket_count": len(overlaps),
            }
        )
    incident_count = len(case_results)
    detected_count = sum(row["detected"] for row in case_results)
    total_normal_decisions = len(include_normal) * len(METRICS)
    total_incident_decisions = len(incident_buckets) * len(METRICS)
    total_negative = total_normal_decisions + sum(
        not labels.get(
            (row.bucket.trading_date, row.bucket.slot_start_local, metric)
        )
        for row in incident_buckets
        for metric in METRICS
    )
    false_alert_episodes = _episode_count(normal_flags)
    delay_values = [
        row["delay_min"] for row in case_results if row["delay_min"] is not None
    ]

    def strata(field: str) -> dict[str, dict[str, Any]]:
        values = sorted({str(row[field]) for row in case_results})
        result: dict[str, dict[str, Any]] = {}
        for value in values:
            selected = [
                row for row in case_results if str(row[field]) == value
            ]
            detected = sum(row["detected"] for row in selected)
            delays = [
                row["delay_min"]
                for row in selected
                if row["delay_min"] is not None
            ]
            result[value] = {
                "incidents": len(selected),
                "detected": detected,
                "missed": len(selected) - detected,
                "recall": detected / len(selected) if selected else None,
                "median_detection_delay_min": (
                    statistics.median(delays) if delays else None
                ),
            }
        return result

    return {
        "incident_count": incident_count,
        "detected_incidents": detected_count,
        "missed_incidents": incident_count - detected_count,
        "incident_recall": detected_count / incident_count if incident_count else None,
        "precision": (
            sample_tp / (sample_tp + sample_fp)
            if sample_tp + sample_fp
            else None
        ),
        "false_positive_rate": (
            sample_fp / (sample_fp + sample_tn)
            if sample_fp + sample_tn
            else None
        ),
        "sample_level": {
            "TP": sample_tp,
            "FP": sample_fp,
            "TN": sample_tn,
            "FN": sample_fn,
            "positive_windows": sample_tp + sample_fn,
            "negative_windows": sample_fp + sample_tn,
        },
        "normal_control": {
            "metric_decisions": total_normal_decisions,
            "false_positives": sum(normal_fp_by_metric.values()),
            "false_positive_rate": (
                sum(normal_fp_by_metric.values()) / total_normal_decisions
                if total_normal_decisions
                else None
            ),
            "false_alert_episodes": false_alert_episodes,
            "false_positives_by_metric": normal_fp_by_metric,
            "transition_bucket_metric_false_positives": transition_fps,
            "transition_bucket_count": sum(
                record.bucket.is_session_start for record in include_normal
            ),
        },
        "median_detection_delay_min": (
            statistics.median(delay_values) if delay_values else None
        ),
        "mean_detection_delay_min": (
            statistics.mean(delay_values) if delay_values else None
        ),
        "strata": {
            "metric": strata("metric"),
            "session": strata("session"),
            "direction": strata("direction"),
            "magnitude": strata("magnitude"),
            "duration_min": strata("duration_min"),
            "baseline_readiness": strata("readiness_state"),
        },
        "incident_cases": case_results,
        "incident_window_count": total_incident_decisions,
        "negative_decision_window_count": total_negative,
    }


def _materialize_buckets(
    *,
    seed: int,
    stream: int,
    dates: list[date],
    incidents: list[Incident] = (),
) -> list[BucketRecord]:
    return list(
        _generate_buckets(
            seed=seed,
            stream=stream,
            trading_dates=dates,
            incidents=incidents,
        )
    )


def _score_records(
    buckets: list[BucketRecord],
    references: dict[tuple[str, str, Metric], MetricReference],
    thresholds: dict[str, dict[tuple[Metric, str], float]] | None,
) -> list[DecisionRecord]:
    return [
        _score_bucket(bucket, references, thresholds)
        for bucket in buckets
    ]


def _run_seed_partition(
    *,
    seed: int,
    training_dates: list[date],
    normal_dates: list[date],
    incident_dates: list[date],
    templates: list[dict[str, Any]],
    thresholds: dict[str, dict[tuple[Metric, str], float]] | None,
) -> tuple[
    list[DecisionRecord],
    list[DecisionRecord],
    list[Incident],
    dict[str, int],
]:
    references = _build_references(seed=seed, training_dates=training_dates)
    normal_buckets = _materialize_buckets(
        seed=seed,
        stream=SEED_STREAMS["normal"],
        dates=normal_dates,
    )
    incidents = _remap_incidents(templates, seed, incident_dates)
    incident_buckets = _materialize_buckets(
        seed=seed,
        stream=SEED_STREAMS["incident"],
        dates=incident_dates,
        incidents=incidents,
    )
    expected_by_slot: dict[tuple[date, str, Metric], list[float]] = defaultdict(list)
    for incident in incidents:
        if incident.phase11_8_target_median is not None:
            expected_by_slot[
                (
                    incident.trading_date,
                    incident.slot_start_local,
                    incident.metric,
                )
            ].append(incident.phase11_8_target_median)
    actual_by_slot = {
        (
            bucket.trading_date,
            bucket.slot_start_local,
            metric,
        ): statistics.median(bucket.values[metric])
        for bucket in incident_buckets
        for metric in METRICS
    }
    replay_checks = 0
    replay_mismatches = 0
    for key, expected_values in expected_by_slot.items():
        actual = actual_by_slot[key]
        for expected in expected_values:
            replay_checks += 1
            if not math.isclose(actual, expected, rel_tol=0.0, abs_tol=1e-9):
                replay_mismatches += 1
    if replay_mismatches:
        raise ValueError(
            "Reconstructed Phase 11.8 samples failed first-window median "
            f"validation: {replay_mismatches}/{replay_checks} mismatches."
        )
    normal_decisions = _score_records(normal_buckets, references, thresholds)
    incident_decisions = _score_records(
        incident_buckets, references, thresholds
    )
    return (
        normal_decisions,
        incident_decisions,
        incidents,
        {
            "checks": replay_checks,
            "mismatches": replay_mismatches,
        },
    )


def _evaluate_partition(
    *,
    seeds: tuple[int, ...],
    date_layouts: dict[int, tuple[list[date], list[date], list[date]]],
    templates_by_seed: dict[int, list[dict[str, Any]]],
    thresholds: dict[str, dict[tuple[Metric, str], float]] | None,
) -> dict[str, Any]:
    aggregate: dict[str, Any] = {}
    seed_results: dict[str, Any] = {}
    replay_fidelity: dict[str, dict[str, int]] = {}
    for seed in seeds:
        training_dates, normal_dates, incident_dates = date_layouts[seed]
        normal, incident, cases, replay_check = _run_seed_partition(
            seed=seed,
            training_dates=training_dates,
            normal_dates=normal_dates,
            incident_dates=incident_dates,
            templates=templates_by_seed[seed],
            thresholds=thresholds,
        )
        replay_fidelity[str(seed)] = replay_check
        seed_results[str(seed)] = {
            method: _method_metrics(
                method, incident, cases, include_normal=normal
            )
            for method in METHODS
        }
    for method in METHODS:
        case_rows = [
            case
            for result in seed_results.values()
            for case in result[method]["incident_cases"]
        ]
        normal_metrics = [
            result[method]["normal_control"]
            for result in seed_results.values()
        ]
        detected = sum(row["detected"] for row in case_rows)
        delays = [
            row["delay_min"] for row in case_rows if row["delay_min"] is not None
        ]
        episodes = sum(item["false_alert_episodes"] for item in normal_metrics)
        false_positives = sum(item["false_positives"] for item in normal_metrics)
        normal_decisions = sum(item["metric_decisions"] for item in normal_metrics)
        transition_fps = sum(
            item["transition_bucket_metric_false_positives"]
            for item in normal_metrics
        )
        sample_level = {
            key: sum(
                result[method]["sample_level"][key]
                for result in seed_results.values()
            )
            for key in ("TP", "FP", "TN", "FN")
        }
        sample_precision = (
            sample_level["TP"] / (sample_level["TP"] + sample_level["FP"])
            if sample_level["TP"] + sample_level["FP"]
            else None
        )
        sample_false_positive_rate = (
            sample_level["FP"] / (sample_level["FP"] + sample_level["TN"])
            if sample_level["FP"] + sample_level["TN"]
            else None
        )
        aggregate[method] = {
            "incident_count": len(case_rows),
            "detected_incidents": detected,
            "missed_incidents": len(case_rows) - detected,
            "incident_recall": detected / len(case_rows) if case_rows else None,
            "normal_control_metric_decisions": normal_decisions,
            "normal_control_false_positives": false_positives,
            "normal_control_false_positive_rate": (
                false_positives / normal_decisions if normal_decisions else None
            ),
            "normal_control_false_alert_episodes": episodes,
            "normal_control_session_transition_false_positives": transition_fps,
            "sample_level": {
                **sample_level,
                "positive_windows": sample_level["TP"] + sample_level["FN"],
                "negative_windows": sample_level["FP"] + sample_level["TN"],
            },
            "sample_level_precision": sample_precision,
            "sample_level_false_positive_rate": sample_false_positive_rate,
            "median_detection_delay_min": (
                statistics.median(delays) if delays else None
            ),
            "mean_detection_delay_min": (
                statistics.mean(delays) if delays else None
            ),
            "strata": _aggregate_strata(case_rows),
        }
    return {
        "aggregate": aggregate,
        "per_seed": seed_results,
        "phase11_8_replay_fidelity": replay_fidelity,
    }


def _aggregate_strata(case_rows: list[dict[str, Any]]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for field in (
        "metric",
        "session",
        "direction",
        "magnitude",
        "duration_min",
        "readiness_state",
    ):
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in case_rows:
            groups[str(row[field])].append(row)
        output[field] = {}
        for key, rows in groups.items():
            detected = sum(row["detected"] for row in rows)
            delays = [
                row["delay_min"] for row in rows if row["delay_min"] is not None
            ]
            output[field][key] = {
                "incidents": len(rows),
                "detected": detected,
                "missed": len(rows) - detected,
                "recall": detected / len(rows) if rows else None,
                "median_detection_delay_min": (
                    statistics.median(delays) if delays else None
                ),
            }
    return output


def _select_candidate_method(
    development_results: dict[str, dict[str, Any]],
) -> str | None:
    candidates = (
        "within_bucket_evidence",
        "multi_signal_only",
        "combined_experimental",
    )
    eligible = [
        method
        for method in candidates
        if method in development_results
        and development_results[method]["normal_control_false_positives"] == 0
        and development_results[method][
            "normal_control_session_transition_false_positives"
        ]
        == 0
        and development_results[method]["median_detection_delay_min"] is not None
        and development_results[method]["median_detection_delay_min"] <= 15
    ]
    if not eligible:
        return None
    return max(
        eligible,
        key=lambda method: development_results[method]["incident_recall"],
    )


def _candidate_gate_report(
    results: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    report: dict[str, dict[str, Any]] = {}
    for method in (
        "within_bucket_evidence",
        "multi_signal_only",
        "combined_experimental",
    ):
        metrics = results[method]
        failed_gates = []
        if metrics["normal_control_false_positives"] != 0:
            failed_gates.append("normal_control_false_positives")
        if metrics["normal_control_session_transition_false_positives"] != 0:
            failed_gates.append("session_transition_false_positives")
        delay = metrics["median_detection_delay_min"]
        if delay is None or delay > 15:
            failed_gates.append("median_detection_delay")
        report[method] = {
            "eligible": not failed_gates,
            "failed_gates": failed_gates,
        }
    return report


def _compare_recorded_official_decisions(
    phase11: dict[str, Any],
    original_replay: dict[str, Any],
) -> dict[str, Any]:
    recorded_cases = phase11["results"]["metric_bucket_detector"][
        "incident_cases"
    ]
    replay_cases = {
        row["incident_id"]: row
        for seed_result in original_replay["per_seed"].values()
        for row in seed_result["official_median_mad_replay"]["incident_cases"]
    }
    if len(replay_cases) != len(recorded_cases):
        raise ValueError(
            "Recorded and replay incident counts differ: "
            f"{len(recorded_cases)} vs {len(replay_cases)}."
        )
    disagreements = [
        {
            "incident_id": row["incident_id"],
            "recorded_official_detected": bool(row["detected"]),
            "fixed_reference_replay_detected": bool(
                replay_cases[row["incident_id"]]["detected"]
            ),
            "metric": row["metric"],
            "session": row["session"],
            "duration_min": row["duration_min"],
        }
        for row in recorded_cases
        if bool(row["detected"])
        != bool(replay_cases[row["incident_id"]]["detected"])
    ]
    return {
        "incident_count": len(recorded_cases),
        "recorded_official_detected": sum(
            bool(row["detected"]) for row in recorded_cases
        ),
        "fixed_reference_replay_detected": sum(
            bool(row["detected"]) for row in replay_cases.values()
        ),
        "decision_disagreement_count": len(disagreements),
        "decision_disagreements": disagreements,
        "interpretation": (
            "The official baseline builder selects recent eligible same-slot "
            "buckets across up to 28 prior trading dates; this replay freezes "
            "seven values from the 14-day training set. This reference-window "
            "difference means the replay is not equivalent to the persisted "
            "official pipeline, though exact per-case attribution requires "
            "the original evaluation database and runner."
        ),
    }


def run_evaluation() -> dict[str, Any]:
    """Run calibration, original-protocol replay, and unseen-seed holdout."""
    phase11 = _read_phase11_8()
    templates = _scenario_templates(phase11)
    original_seeds = tuple(int(seed) for seed in phase11["dataset"]["seeds"])
    original_layout = {
        seed: (
            [date.fromisoformat(value) for value in phase11["dataset"]["calibration_dates"]],
            [date.fromisoformat(value) for value in phase11["dataset"]["normal_holdout_dates"]],
            [date.fromisoformat(value) for value in phase11["dataset"]["incident_holdout_dates"]],
        )
        for seed in original_seeds
    }
    calibration_seeds = (21501, 21502)
    holdout_seeds = (21601, 21602)
    development_seeds = (21401,)
    development_layout = _date_layout(date(2026, 3, 2))
    calibration_layout = _date_layout(date(2026, 8, 5))
    holdout_layout = _date_layout(date(2026, 10, 5))
    layouts: dict[int, tuple[list[date], list[date], list[date]]] = {}
    for seed in development_seeds:
        layouts[seed] = development_layout
    for seed in calibration_seeds:
        layouts[seed] = calibration_layout
    for seed in holdout_seeds:
        layouts[seed] = holdout_layout

    template = templates[min(original_seeds)]
    template_map = {
        seed: template
        for seed in (*development_seeds, *calibration_seeds, *holdout_seeds)
    }

    calibration_normal_scores = []
    calibration_datasets: dict[str, Any] = {}
    for seed in calibration_seeds:
        training_dates, normal_dates, _ = layouts[seed]
        references = _build_references(seed=seed, training_dates=training_dates)
        scores = _candidate_scores_for_normal(
            seed=seed,
            references=references,
            normal_dates=normal_dates,
        )
        calibration_normal_scores.append(scores)
        calibration_datasets[str(seed)] = {
            "training_dates": [day.isoformat() for day in training_dates],
            "normal_calibration_dates": [day.isoformat() for day in normal_dates],
            "incident_holdout_dates_not_used_for_calibration": [
                day.isoformat() for day in layouts[seed][2]
            ],
            "reference_slots": len(references) // len(METRICS),
            "clean_control_buckets_per_session": {
                session: sum(
                    len(scores["within_bucket_evidence"].get((metric, session), []))
                    for metric in METRICS
                )
                // len(METRICS)
                for session in ("opening", "active_trading", "closing")
            },
        }
    thresholds, threshold_report = _calibrate_thresholds(
        calibration_normal_scores
    )

    development = _evaluate_partition(
        seeds=development_seeds,
        date_layouts=layouts,
        templates_by_seed=template_map,
        thresholds=thresholds,
    )
    original = _evaluate_partition(
        seeds=original_seeds,
        date_layouts=original_layout,
        templates_by_seed={
            seed: templates[seed] for seed in original_seeds
        },
        thresholds=thresholds,
    )
    holdout = _evaluate_partition(
        seeds=holdout_seeds,
        date_layouts=layouts,
        templates_by_seed=template_map,
        thresholds=thresholds,
    )
    selected_method = _select_candidate_method(development["aggregate"])
    development_selection = (
        development["aggregate"][selected_method]
        if selected_method is not None
        else None
    )
    holdout_selection = (
        holdout["aggregate"][selected_method]
        if selected_method is not None
        else None
    )
    holdout_pass = (
        holdout_selection is not None
        and holdout_selection["incident_recall"] >= 0.80
        and holdout_selection["normal_control_false_positives"] == 0
        and holdout_selection[
            "normal_control_session_transition_false_positives"
        ]
        == 0
        and holdout_selection["median_detection_delay_min"] is not None
        and holdout_selection["median_detection_delay_min"] <= 15
    )
    recorded_decision_comparison = _compare_recorded_official_decisions(
        phase11, original
    )
    return {
        "phase": REPORT_VERSION,
        "synthetic_only": True,
        "official_pipeline_modified": False,
        "api_or_dashboard_integrated": False,
        "holdout_tuning": False,
        "scoring_version": "experimental-15m-evidence-v1",
        "acceptance_gates": {
            "incident_recall_target": 0.80,
            "normal_control_false_positives": 0,
            "session_transition_false_positives": 0,
            "median_detection_delay_max_minutes": 15,
            "gate_selection_uses_holdout": False,
        },
        "reference_baseline": {
            "source_report": str(PHASE_11_8_REPORT.relative_to(ROOT)),
            "total_incidents": OFFICIAL_BASELINE_RESULTS["incidents"],
            "detected_incidents": OFFICIAL_BASELINE_RESULTS["detected"],
            "missed_incidents": OFFICIAL_BASELINE_RESULTS["missed"],
            "incident_recall": OFFICIAL_BASELINE_RESULTS["incident_recall"],
            "false_alert_episodes": OFFICIAL_BASELINE_RESULTS[
                "false_alert_episodes"
            ],
            "warning": (
                "Recorded Phase 11.8 result from the actual official pipeline; "
                "the Phase 11.8 evaluation runner was not present in the workspace."
            ),
        },
        "protocol": {
            "samples_per_bucket": 900,
            "buckets_per_trading_day": 25,
            "training_days": TRAINING_DAY_COUNT,
            "normal_calibration_days": NORMAL_DAY_COUNT,
            "incident_days": INCIDENT_DAY_COUNT,
            "incident_count_per_seed": 306,
            "incident_definition": (
                "An incident is detected once if any overlapping 15-minute "
                "bucket for its metric is flagged in the expected direction. "
                "Delay is first correct bucket completion minus incident start."
            ),
            "false_positive_constraint": (
                "Thresholds are selected above every normal calibration score. "
                "Independent normal controls and session-start buckets are "
                "evaluated separately; any holdout false positive blocks "
                "integration under this evaluation."
            ),
            "scan_durations_seconds": [60, 180, 300, 900],
            "scan_stride_seconds": 5,
            "reference_strategy": (
                "Immutable, per-second median/MAD profiles for each session "
                "and exact slot built from 14 clean training days; no holdout "
                "bucket is admitted to reference state."
            ),
        },
        "calibration": {
            "seeds": list(calibration_seeds),
            "datasets": calibration_datasets,
            "selected_thresholds": threshold_report,
        },
        "development": {
            "seeds": list(development_seeds),
            "date_layout": {
                "training": [day.isoformat() for day in development_layout[0]],
                "normal": [day.isoformat() for day in development_layout[1]],
                "incident": [day.isoformat() for day in development_layout[2]],
            },
            "results": development["aggregate"],
        },
        "candidate_selection": {
            "selected_on_development_only": selected_method,
            "development_candidate_gates": _candidate_gate_report(
                development["aggregate"]
            ),
            "unseen_seed_candidate_gates": _candidate_gate_report(
                holdout["aggregate"]
            ),
            "development_metrics": development_selection,
            "unseen_seed_holdout_metrics": holdout_selection,
            "holdout_passes_all_acceptance_gates": bool(holdout_pass),
            "integration_recommendation": (
                "Candidate is eligible for a separately approved integration "
                "review; it has not been integrated."
                if holdout_pass
                else (
                    "Do not integrate. No development-selected candidate "
                    "passed all unseen-seed acceptance gates."
                )
            ),
        },
        "phase11_8_reference_protocol_replay": {
            "seeds": list(original_seeds),
            "phase11_8_official_baseline": OFFICIAL_BASELINE_RESULTS,
            "replay_fidelity": original["phase11_8_replay_fidelity"],
            "recorded_official_decision_comparison": (
                recorded_decision_comparison
            ),
            "results": original["aggregate"],
            "per_seed": original["per_seed"],
        },
        "independent_unseen_seed_holdout": {
            "seeds": list(holdout_seeds),
            "date_layout": {
                str(seed): {
                    "training": [day.isoformat() for day in layouts[seed][0]],
                    "normal": [day.isoformat() for day in layouts[seed][1]],
                    "incident": [day.isoformat() for day in layouts[seed][2]],
                }
                for seed in holdout_seeds
            },
            "results": holdout["aggregate"],
            "per_seed": holdout["per_seed"],
        },
        "ablation_methods": {
            "official_median_mad_replay": (
                "Current metric median/MAD formula with the latest seven "
                "session/slot reference buckets. This is a scorer replay, not "
                "the full persisted official pipeline."
            ),
            "within_bucket_evidence": (
                "Calibrated robust standardized scans across 60/180/300/900 "
                "second intervals; no cross-metric support."
            ),
            "multi_signal_only": (
                "Calibrated whole-bucket mean and directional tail evidence "
                "with limited same-direction support from other metrics."
            ),
            "session_baseline_only": (
                "Immutable 14-day session/slot reference, scored using the "
                "current official median/MAD rule; isolates the effect of "
                "using all reference buckets instead of only the latest seven."
            ),
            "combined_experimental": (
                "Within-bucket scan plus capped, same-direction cross-metric "
                "support. Thresholds calibrated on normal controls only."
            ),
        },
        "limitations": [
            "Synthetic generator and project calendar are not production data.",
            "The original Phase 11.8 report is used as the recorded reference; "
            "its original evaluation source runner was not present.",
            "The experimental replay checks target medians against stored "
            "Phase 11.8 ground-truth summaries before its result is accepted.",
            "The fixed-reference official-formula replay has persisted "
            "decision disagreements; it is not an exact reproduction of the "
            "official rolling-reference pipeline.",
            "The new holdout shares the generator design but uses unseen seeds "
            "and non-overlapping dates.",
        ],
    }


def _write_outputs(result: dict[str, Any]) -> None:
    report_path = ROOT / "reports" / f"{REPORT_VERSION}.json"
    summary_path = ROOT / "reports" / f"{REPORT_VERSION}_summary.md"
    config_path = ROOT / "reports" / f"{REPORT_VERSION}_selected_config.json"
    output_paths = (report_path, summary_path, config_path)
    existing = [path for path in output_paths if path.exists()]
    if existing:
        raise FileExistsError(
            "Refusing to overwrite evaluation output(s): "
            + ", ".join(str(path) for path in existing)
        )

    report_path.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    config = {
        "version": result["scoring_version"],
        "selected_method": result["candidate_selection"][
            "selected_on_development_only"
        ],
        "thresholds": result["calibration"]["selected_thresholds"],
        "holdout_passes_all_acceptance_gates": result["candidate_selection"][
            "holdout_passes_all_acceptance_gates"
        ],
        "official_pipeline_modified": False,
        "api_or_dashboard_integrated": False,
    }
    config_path.write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    lines = [
        "# Phase 11.9 — Experimental 15-Minute Detector v1",
        "",
        "## Evaluation scope",
        "",
        "This is an isolated synthetic evaluation. The official detector, API, "
        "dashboard, configuration, and databases were not modified.",
        "Calibration thresholds use normal controls only. Development selects "
        "the candidate; unseen-seed holdout is evaluated once and is not used "
        "for tuning.",
        "",
        "## Acceptance gates",
        "",
        "- Incident-level recall: at least 80%.",
        "- Zero false positives on independent normal controls.",
        "- Zero false positives at session-transition buckets.",
        "- Median detection delay no greater than 15 minutes.",
        "",
        "## Results",
        "",
        "| Evaluation | Method | Recall | Detected / total | Normal FPs | "
        "Transition FPs | Sample precision | Sample FPR | Median delay (min) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    result_sections = (
        ("Development", result["development"]["results"]),
        (
            "Phase 11.8 replay",
            result["phase11_8_reference_protocol_replay"]["results"],
        ),
        (
            "Unseen-seed holdout",
            result["independent_unseen_seed_holdout"]["results"],
        ),
    )
    for label, methods in result_sections:
        for method, metrics in methods.items():
            lines.append(
                f"| {label} | `{method}` | "
                f"{metrics['incident_recall']:.1%} | "
                f"{metrics['detected_incidents']}/{metrics['incident_count']} | "
                f"{metrics['normal_control_false_positives']} | "
                f"{metrics['normal_control_session_transition_false_positives']} | "
                f"{metrics['sample_level_precision']:.1%} | "
                f"{metrics['sample_level_false_positive_rate']:.2%} | "
                f"{metrics['median_detection_delay_min']!s} |"
            )
    candidate = result["candidate_selection"]
    lines.extend(
        [
            "",
            "## Decision",
            "",
            f"- Development-selected candidate: "
            f"`{candidate['selected_on_development_only'] or 'None'}`.",
            f"- Unseen-seed acceptance: "
            f"{'PASS' if candidate['holdout_passes_all_acceptance_gates'] else 'FAIL'}.",
            f"- Recommendation: {candidate['integration_recommendation']}",
            "- Candidate gates failed during development: "
            + "; ".join(
                f"`{method}`: {', '.join(gates['failed_gates']) or 'none'}"
                for method, gates in candidate[
                    "development_candidate_gates"
                ].items()
            )
            + ".",
            "- Phase 11.8 replay fidelity: "
            f"{sum(item['checks'] for item in result['phase11_8_reference_protocol_replay']['replay_fidelity'].values())} "
            "first-window medians matched with "
            f"{sum(item['mismatches'] for item in result['phase11_8_reference_protocol_replay']['replay_fidelity'].values())} "
            "mismatches; "
            f"{result['phase11_8_reference_protocol_replay']['recorded_official_decision_comparison']['decision_disagreement_count']} "
            "persisted detection decisions differed. The official baseline "
            "uses recent eligible buckets across up to 28 prior trading dates; "
            "this replay freezes seven training buckets.",
            "- The Phase 11.8 official baseline is shown as recorded evidence; "
            "its original evaluation runner was unavailable, so the replay "
            "result is not a reproduction of the complete persisted pipeline.",
            "- Synthetic holdout evidence does not establish production "
            "generalization. Do not claim the 80% target unless it passes the "
            "independent holdout gates.",
            "",
            "Detailed per-incident, per-session, and per-seed results are in "
            f"`{report_path.name}`.",
            "",
        ]
    )
    summary_path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    result = run_evaluation()
    _write_outputs(result)
    print(
        json.dumps(
            {
                "outputs": [
                    str(ROOT / "reports" / f"{REPORT_VERSION}.json"),
                    str(ROOT / "reports" / f"{REPORT_VERSION}_summary.md"),
                    str(ROOT / "reports" / f"{REPORT_VERSION}_selected_config.json"),
                ],
                "candidate_selection": result["candidate_selection"],
            },
            indent=2,
            sort_keys=True,
        )
    )
