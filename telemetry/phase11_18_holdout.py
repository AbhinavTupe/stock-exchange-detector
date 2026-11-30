"""Unseen synthetic holdout for 15-minute and one-minute detector comparison."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
import csv
import json
import os
from pathlib import Path
import random
import sqlite3
import statistics
from zoneinfo import ZoneInfo

from telemetry.bucket_analysis import aggregate_15m_bucket, persist_bucket_summary, record_market_calendar_day
from telemetry.config import parse_market_sessions
from telemetry.experimental_shadow import BASELINE_DATABASE_ENV, METRICS, process_shadow_completed_buckets, shadow_database_path
from telemetry.generator import generate_sample
from telemetry.phase11_16_evaluation import _metrics
from telemetry.phase11_18_detector import _clean_references, score_rolling_minutes
from telemetry.storage import initialize_simulation_database

INDIA = ZoneInfo("Asia/Kolkata")
SEED = 111018
PHASE_SLOTS = {
    "opening": (time(9, 15), time(9, 30), time(9, 45)),
    "active_trading": tuple((datetime.combine(date(2000, 1, 1), time(10, 0)) + timedelta(minutes=15*n)).time() for n in range(18)),
    "closing": tuple((datetime.combine(date(2000, 1, 1), time(14, 30)) + timedelta(minutes=15*n)).time() for n in range(4)),
}
DURATIONS = (1, 3, 5, 15)
SEVERITIES = ("LOW", "MEDIUM", "HIGH")
SHIFT_Z = {"LOW": 5.0, "MEDIUM": 8.0, "HIGH": 12.0}
THRESHOLD_1M = 4.0
MIN_PERSISTENCE_SECONDS = 10
LABEL_OVERLAP_SECONDS = 30


def _session_for(start_local: datetime) -> str:
    value = start_local.hour * 60 + start_local.minute
    return "opening" if value < 600 else "active_trading" if value < 870 else "closing"


def _metric_results(rows: list[dict[str, object]], prediction: str) -> dict[str, object]:
    tp = fp = tn = fn = 0
    for row in rows:
        actual = row["actual"] == "ANOMALY"
        predicted = row[prediction] in ("HIGH_ANOMALY", "LOW_ANOMALY", "ANOMALY")
        if actual and predicted: tp += 1
        elif actual: fn += 1
        elif predicted: fp += 1
        else: tn += 1
    result = _metrics(tp, fp, tn, fn)
    result["false_positive_rate"] = fp/(fp+tn) if fp+tn else 0.0
    return result


def _groups(rows: list[dict[str, object]], field: str, prediction: str) -> dict[str, object]:
    groups: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        value = row.get(field)
        if value is not None:
            groups[str(value)].append(row)
    return {key: _metric_results(value, prediction) for key, value in groups.items()}


def generate_holdout(
    database_path: str | Path,
    baseline_path: str | Path,
    report_path: str | Path,
    bucket_csv: str | Path,
    minute_csv: str | Path,
) -> dict[str, object]:
    database = Path(database_path).resolve()
    baseline = Path(baseline_path).resolve()
    if database.exists():
        raise FileExistsError(f"Refusing to overwrite holdout DB: {database}")
    initialize_simulation_database(database, 60)
    rng = random.Random(SEED)
    dates: list[date] = []
    current = date(2027, 1, 4)
    while len(dates) < 20:
        if current.weekday() < 5:
            dates.append(current)
        current += timedelta(days=1)
    cases: list[tuple[date, time, str, str | None, str | None, int, str | None, int]] = []
    for phase in PHASE_SLOTS:
        slots = [(day, slot) for day in dates for slot in PHASE_SLOTS[phase]]
        rng.shuffle(slots)
        anomaly_specs = []
        index = 0
        for duration in DURATIONS:
            for severity in SEVERITIES:
                # Distribute affected metrics; six combinations are multi-metric.
                metric = METRICS[index % len(METRICS)]
                second_metric = METRICS[(index + 1) % len(METRICS)] if index % 6 == 0 else None
                anomaly_specs.append((metric, second_metric, duration, severity, index))
                index += 1
        normal_slots = slots[:12]
        anomaly_slots = slots[12:24]
        for (day, slot), spec in zip(anomaly_slots, anomaly_specs, strict=True):
            metric, second_metric, duration, severity, case_index = spec
            cases.append((day, slot, phase, metric, second_metric, duration, severity, case_index))
        for day, slot in normal_slots:
            cases.append((day, slot, phase, None, None, 0, None, 0))
    cases.sort(key=lambda item: (item[0], item[1]))
    with sqlite3.connect(database) as db:
        db.execute("""CREATE TABLE phase11_18_ground_truth(
            bucket_start_utc TEXT NOT NULL, metric TEXT NOT NULL,
            is_anomaly INTEGER NOT NULL, severity TEXT,
            injection_start_utc TEXT, injection_end_utc TEXT,
            injection_duration_seconds INTEGER NOT NULL,
            PRIMARY KEY(bucket_start_utc,metric))""")
    sessions = parse_market_sessions("09:15-15:30")
    reference_cache: dict[tuple[str,str], dict[str,list[list[float]]]] = {}
    with sqlite3.connect(baseline) as baseline_db:
        for _, slot, phase, *_ in cases:
            key = (phase, slot.strftime("%H:%M"))
            if key not in reference_cache:
                reference_cache[key] = _clean_references(baseline_db, *key)
    all_labels = []
    for n, (day, slot, phase, metric, second_metric, duration, severity, case_index) in enumerate(cases):
        start = datetime.combine(day, slot, tzinfo=INDIA).astimezone(timezone.utc)
        end = start + timedelta(minutes=15)
        injection_start = start + timedelta(
            minutes=min(2 + (case_index % 5), 15 - duration)
        )
        injection_end = injection_start + timedelta(minutes=duration)
        refs = reference_cache[(phase, slot.strftime("%H:%M"))]
        centers: dict[str, list[float]] = {}
        scales: dict[str, list[float]] = {}
        for affected in (metric, second_metric):
            if affected is None or affected in centers:
                continue
            columns = list(zip(*refs[affected], strict=True))
            c, s = [], []
            floor = 150.0 if affected == "tps" else 1.0
            for column in columns:
                center = statistics.median(column)
                mad = statistics.median(abs(value-center) for value in column)
                c.append(center)
                s.append(max(1.4826*mad, floor))
            centers[affected], scales[affected] = c, s
        insert = []
        current_sample = start
        for second in range(900):
            sample = generate_sample(current_sample, sessions, rng=rng)
            cpu, ram, tps = sample.cpu_utilization_pct, sample.ram_utilization_pct, sample.transaction_throughput_tps
            context = {**sample.workload_context, "data_origin":"accelerated_simulation", "simulation_speed":60, "phase11_18_holdout":True, "anomaly_injected":False}
            active = metric is not None and injection_start <= current_sample < injection_end
            if active:
                context["anomaly_injected"] = True
                affected_metrics = [metric] + ([second_metric] if second_metric else [])
                for affected in affected_metrics:
                    context.setdefault("phase11_18_injected_metrics", []).append(affected)
                    value = centers[affected][second] + SHIFT_Z[severity] * scales[affected][second]
                    direction = "HIGH" if (case_index // 3) % 2 == 0 else "LOW"
                    if direction == "LOW":
                        value = max(0.0, centers[affected][second] - SHIFT_Z[severity] * scales[affected][second])
                    if affected == "cpu": cpu = min(100.0,value)
                    elif affected == "ram": ram = min(100.0,value)
                    else: tps = max(0,int(round(value)))
            insert.append((current_sample.isoformat(),sample.source_label,cpu,ram,tps,json.dumps(context,sort_keys=True)))
            current_sample += timedelta(seconds=1)
        with sqlite3.connect(database,timeout=30) as db:
            db.execute("INSERT OR REPLACE INTO market_calendar_dates(local_date,is_trading_day,calendar_source,updated_at_utc) VALUES(?,?,?,?)",(day.isoformat(),1,"Phase 11.18 synthetic unseen holdout",datetime.now(timezone.utc).isoformat()))
            db.executemany("INSERT INTO telemetry_samples(timestamp_utc,source_label,cpu_utilization_pct,ram_utilization_pct,transaction_throughput_tps,workload_context_json) VALUES(?,?,?,?,?,?)",insert)
        summary=aggregate_15m_bucket(database,start,as_of_utc=end)
        if not summary.is_complete or summary.sample_count!=900: raise RuntimeError(f"Incomplete holdout bucket {start}")
        persist_bucket_summary(database,summary)
        for m in METRICS:
            positive=bool(metric is not None and m in (metric,second_metric))
            all_labels.append((start.isoformat(),m,int(positive),severity if positive else None,injection_start.isoformat() if positive else None,injection_end.isoformat() if positive else None,duration*60 if positive else 0))
        if n%12==11: print(f"Generated {n+1}/{len(cases)} holdout buckets",flush=True)
    with sqlite3.connect(database,timeout=30) as db:
        db.executemany("INSERT INTO phase11_18_ground_truth VALUES(?,?,?,?,?,?,?)",all_labels)
    os.environ[BASELINE_DATABASE_ENV]=str(baseline)
    processed=process_shadow_completed_buckets(database)
    if processed!=len(all_labels): raise RuntimeError(f"Scored {processed}/{len(all_labels)} detector rows")
    # Read each target once, then calculate both compatible bucket-level and minute-level outcomes.
    minute_rows=[]
    bucket_rows=[]
    target_data=[]
    with sqlite3.connect(database) as db, sqlite3.connect(shadow_database_path(database)) as side:
        db.row_factory=sqlite3.Row; side.row_factory=sqlite3.Row
        buckets=db.execute("SELECT bucket_start_utc,bucket_end_utc,trading_date,session_phase,slot_start_local,sample_count FROM telemetry_buckets_15m WHERE is_complete=1 ORDER BY bucket_start_utc").fetchall()
        labels={(r[0],r[1]):r[2:] for r in all_labels}
        decisions={(r["bucket_start_utc"],r["metric"]):r for r in side.execute("SELECT * FROM shadow_decisions")}
        for b in buckets:
            samples=db.execute("SELECT timestamp_utc,cpu_utilization_pct,ram_utilization_pct,transaction_throughput_tps FROM telemetry_samples WHERE timestamp_utc>=? AND timestamp_utc<? ORDER BY timestamp_utc",(b["bucket_start_utc"],b["bucket_end_utc"])).fetchall()
            target_data.append((b,samples))
    with sqlite3.connect(baseline) as base:
        base.row_factory=sqlite3.Row
        reference_cache2={}
        for bucket,samples in target_data:
            phase,slot=bucket["session_phase"],bucket["slot_start_local"]
            refkey=(phase,slot)
            if refkey not in reference_cache2: reference_cache2[refkey]=_clean_references(base,phase,slot)
            bucket_predictions={}
            for metric,col in zip(METRICS,range(1,4),strict=True):
                values=[float(row[col]) for row in samples]
                d=decisions[(bucket["bucket_start_utc"],metric)]
                actual,sev,inj_start,inj_end,duration_s=labels[(bucket["bucket_start_utc"],metric)]
                original_pred=d["experimental_status"] in ("HIGH_ANOMALY","LOW_ANOMALY")
                if_pred=d["isolation_forest_status"] in ("HIGH_ANOMALY","LOW_ANOMALY")
                minute_scores=score_rolling_minutes(
                    values,
                    reference_cache2[refkey][metric],
                    threshold=THRESHOLD_1M,
                    scale_floor=150.0 if metric=="tps" else 1.0,
                )
                for score in minute_scores:
                    win_start=datetime.fromisoformat(bucket["bucket_start_utc"])+timedelta(seconds=score["window_offset_seconds"])
                    win_end=win_start+timedelta(minutes=1)
                    overlap=0
                    if actual:
                        overlap=max(0,(min(win_end,datetime.fromisoformat(inj_end))-max(win_start,datetime.fromisoformat(inj_start))).total_seconds())
                    positive=overlap>=LABEL_OVERLAP_SECONDS
                    minute_rows.append({
                        "session":phase,"metric":metric,
                        "severity":sev if positive else None,
                        "duration_minutes":duration_s/60 if positive else None,
                        "actual":"ANOMALY" if positive else "NORMAL",
                        "prediction":score["status"],"score":score["score"],
                        "threshold":score["threshold"],
                        "longest_abnormal_run_seconds":score["longest_abnormal_run_seconds"],
                        "offset":score["window_offset_seconds"],
                        "window_start_utc":win_start.isoformat(),
                        "window_end_utc":win_end.isoformat(),
                        "overlap_seconds":overlap,
                        "injection_start_utc":inj_start,
                        "injection_end_utc":inj_end,
                        "bucket_start_utc":bucket["bucket_start_utc"]
                    })
                minute_fired=any(score["status"] in ("HIGH_ANOMALY","LOW_ANOMALY") for score in minute_scores)
                bucket_predictions[metric]=minute_fired
                bucket_rows.append({
                    "bucket_start_utc":bucket["bucket_start_utc"],"bucket_end_utc":bucket["bucket_end_utc"],"session":phase,"metric":metric,"sample_count":bucket["sample_count"],"actual":"ANOMALY" if actual else "NORMAL","severity":sev,"duration_minutes":duration_s/60 if actual else None,"injection_start_utc":inj_start,"injection_end_utc":inj_end,
                    "phase11_10":d["experimental_status"],"phase11_10_score":d["score"],"phase11_10_threshold":d["threshold"],"phase11_10_readiness":d["readiness_state"],"isolation_forest":d["isolation_forest_status"],"isolation_forest_score":d["isolation_forest_score"],"phase11_18": "ANOMALY" if minute_fired else "NORMAL","agreement":"AGREE" if original_pred==if_pred else "DISAGREE",
                        "baseline_expected":d["baseline_median"],
                        "phase11_18_best_minute":
                            max(minute_scores,key=lambda x:x["score"]),
                    "cpu_actual_average":statistics.fmean(float(row[1]) for row in samples) if metric=="cpu" else None,
                    "ram_actual_average":statistics.fmean(float(row[2]) for row in samples) if metric=="ram" else None,
                    "tps_actual_average":statistics.fmean(float(row[3]) for row in samples) if metric=="tps" else None,
                })
    # Consolidate one bucket row containing all metric columns and ensure exactly 72 output rows.
    consolidated={}
    for row in bucket_rows:
        key=row["bucket_start_utc"]
        record=consolidated.setdefault(key,{k:v for k,v in row.items() if k not in ("metric","actual","severity","duration_minutes","injection_start_utc","injection_end_utc","phase11_10","phase11_10_score","phase11_10_threshold","phase11_10_readiness","isolation_forest","isolation_forest_score","phase11_18","agreement","cpu_actual_average","ram_actual_average","tps_actual_average","baseline_expected","phase11_18_best_minute")})
        m=row["metric"]
        for k in ("actual","severity","duration_minutes","phase11_10","phase11_10_score","phase11_10_threshold","phase11_10_readiness","isolation_forest","isolation_forest_score","phase11_18","agreement","baseline_expected"):
            record[f"{m}_{k}"]=row[k]
        record[f"{m}_injection_start_utc"]=row["injection_start_utc"]
        record[f"{m}_injection_end_utc"]=row["injection_end_utc"]
        record[f"{m}_actual_average"]=row[f"{m}_actual_average"]
        score=row["phase11_18_best_minute"]
        record[f"{m}_phase11_18_1m_best_score"]=score["score"]
        record[f"{m}_phase11_18_1m_best_status"]=score["status"]
        record[f"{m}_phase11_18_1m_expected"]=score["expected_mean"]
        record[f"{m}_phase11_18_1m_actual"]=score["target_mean"]
        record[f"{m}_phase11_18_1m_offset_seconds"]=score["window_offset_seconds"]
    bucket_csv=Path(bucket_csv); bucket_csv.parent.mkdir(parents=True,exist_ok=True)
    with bucket_csv.open("w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=list(next(iter(consolidated.values())).keys())); writer.writeheader(); writer.writerows(consolidated.values())
    minute_csv=Path(minute_csv); minute_csv.parent.mkdir(parents=True,exist_ok=True)
    with minute_csv.open("w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=list(minute_rows[0].keys())); writer.writeheader(); writer.writerows(minute_rows)
    models15={
        "phase_11_10":_metric_results(bucket_rows,"phase11_10"),
        "isolation_forest":_metric_results(bucket_rows,"isolation_forest"),
        "phase_11_18_bucket_any_1m_alarm":_metric_results(bucket_rows,"phase11_18"),
    }
    # Reformat actual field expected by metric helper for 15m rows.
    for model_key,pred in (("phase_11_10","phase11_10"),("isolation_forest","isolation_forest"),("phase_11_18_bucket_any_1m_alarm","phase11_18")):
        models15[model_key]=_metric_results([{"actual":r["actual"],pred:r[pred]} for r in bucket_rows],pred)
    models1m={"phase_11_18":_metric_results(minute_rows,"prediction")}
    sessions={s:{"15m":{
        name:_metric_results([{"actual":r["actual"],pred:r[pred]} for r in bucket_rows if r["session"]==s],pred)
        for name,pred in (("phase_11_10","phase11_10"),("isolation_forest","isolation_forest"),("phase_11_18","phase11_18"))
    },"1m":_metric_results([r for r in minute_rows if r["session"]==s],"prediction")} for s in ("opening","active_trading","closing")}
    metrics={m:{"15m":{
        name:_metric_results([{"actual":r["actual"],pred:r[pred]} for r in bucket_rows if r["metric"]==m],pred)
        for name,pred in (("phase_11_10","phase11_10"),("isolation_forest","isolation_forest"),("phase_11_18","phase11_18"))
    },"1m":_metric_results([r for r in minute_rows if r["metric"]==m],"prediction")} for m in METRICS}
    severity={}
    duration={}
    for field in ("severity","duration_minutes"):
        groups={}
        for value in sorted({str(r[field]) for r in bucket_rows if r[field] is not None}):
            subset=[r for r in bucket_rows if str(r[field])==value]
            subset += [r for r in bucket_rows if r["actual"]=="NORMAL"]
            groups[value]={name:_metric_results([{"actual":r["actual"],pred:r[pred]} for r in subset],pred) for name,pred in (("phase_11_10","phase11_10"),("isolation_forest","isolation_forest"),("phase_11_18","phase11_18"))}
        (severity if field=="severity" else duration).update(groups)
    def delay_summary(model: str) -> dict[str, object]:
        values=[]
        missed_events=0
        for event in bucket_rows:
            if event["actual"]!="ANOMALY":
                continue
            onset=datetime.fromisoformat(event["injection_start_utc"])
            if model=="phase_11_18_1m":
                fired=[
                    datetime.fromisoformat(row["window_end_utc"])
                    for row in minute_rows
                    if row["bucket_start_utc"]==event["bucket_start_utc"]
                    and row["metric"]==event["metric"]
                    and row["prediction"] in ("HIGH_ANOMALY","LOW_ANOMALY")
                    and datetime.fromisoformat(row["window_end_utc"])>=onset
                ]
                detected=min(fired) if fired else None
            else:
                status=event["phase11_10"] if model=="phase_11_10" else event["isolation_forest"]
                detected=datetime.fromisoformat(event["bucket_end_utc"]) if status in ("HIGH_ANOMALY","LOW_ANOMALY") else None
            if detected is None:
                missed_events+=1
            else:
                values.append((detected-onset).total_seconds())
        return {
            "detected_events":len(values),
            "missed_events":missed_events,
            "mean_delay_seconds":statistics.fmean(values) if values else None,
            "median_delay_seconds":statistics.median(values) if values else None,
            "minimum_delay_seconds":min(values) if values else None,
            "maximum_delay_seconds":max(values) if values else None,
            "delay_basis":"bucket close for 15-minute models; end of first alarmed rolling one-minute window for Phase 11.18"
        }
    minute_severity={}
    minute_duration={}
    for field,destination in (("severity",minute_severity),("duration_minutes",minute_duration)):
        for value in sorted({str(r[field]) for r in minute_rows if r[field] is not None}):
            subset=[r for r in minute_rows if str(r[field])==value]
            subset += [r for r in minute_rows if r["actual"]=="NORMAL"]
            destination[value]=_metric_results(subset,"prediction")
    delays={name:delay_summary(name) for name in ("phase_11_10","isolation_forest","phase_11_18_1m")}
    # Detection delay uses bucket close for original detectors and end of first
    # qualifying minute window for Phase 11.18; unobserved incidents remain null.
    with sqlite3.connect(database) as integrity_db:
        integrity = integrity_db.execute("PRAGMA quick_check").fetchone()[0]
    report={
        "phase":"11.18",
        "status":"INCOMPLETE" if models15["phase_11_18_bucket_any_1m_alarm"]["recall"] <= models15["phase_11_10"]["recall"] else "COMPLETE_EXPERIMENTAL",
        "evaluation_status":"COMPLETE" if len(cases)==72 else "INCOMPLETE",
        "acceptance":{
            "status":"NOT_MET" if models15["phase_11_18_bucket_any_1m_alarm"]["recall"] <= models15["phase_11_10"]["recall"] else "MET",
            "reason":"Phase 11.18 did not exceed Phase 11.10 recall on the comparable 15-minute bucket x metric unit." if models15["phase_11_18_bucket_any_1m_alarm"]["recall"] <= models15["phase_11_10"]["recall"] else "Phase 11.18 exceeded Phase 11.10 recall on the comparable 15-minute bucket x metric unit."
        },
        "holdout":"unseen synthetic holdout; separate from Phase 11.17 development",
        "seed":SEED,"database":str(database),"baseline_database":str(baseline),
        "buckets":len(cases),"samples":len(cases)*900,"bucket_metric_decisions":len(bucket_rows),
        "one_minute_windows":len(minute_rows),"session_bucket_counts":{s:sum(c[2]==s for c in cases) for s in PHASE_SLOTS},
        "anomaly_durations_minutes":list(DURATIONS),"severity_levels":list(SEVERITIES),
        "multi_metric_cases":sum(c[4] is not None for c in cases),
        "one_minute_detector":{"threshold_robust_z":THRESHOLD_1M,"minimum_abnormal_run_seconds":MIN_PERSISTENCE_SECONDS,"window_seconds":60,"stride_seconds":15,"ground_truth_overlap_seconds":LABEL_OVERLAP_SECONDS},
        "15m_results":models15,"1m_results":models1m,"session_wise":sessions,"metric_wise":metrics,"severity_wise":severity,"duration_wise":duration,"minute_severity_wise":minute_severity,"minute_duration_wise":minute_duration,"detection_delay":delays,
        "training_test_leakage":False,"training_source":"Seven clean same-session/same-slot buckets from separate Phase 11.15 history; no holdout records.",
        "csv_bucket_details":str(bucket_csv),"csv_minute_details":str(minute_csv),
        "sqlite_integrity":integrity,
        "limitations":["Synthetic-only controlled holdout; not production validation.","15-minute detector results are completed-bucket decisions. One-minute results are overlapping 60-second windows at 15-second steps and use >=30s incident overlap labels.","Minute threshold and 10-second persistence rule were fixed before this holdout; not tuned on this dataset."]
    }
    Path(report_path).write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    return report


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Generate an isolated Phase 11.18 synthetic holdout.")
    parser.add_argument("--database",required=True)
    parser.add_argument("--baseline-database",required=True)
    parser.add_argument("--report",required=True)
    parser.add_argument("--bucket-csv",required=True)
    parser.add_argument("--minute-csv",required=True)
    args=parser.parse_args()
    result=generate_holdout(args.database,args.baseline_database,args.report,args.bucket_csv,args.minute_csv)
    print(json.dumps({"status":result["status"],"buckets":result["buckets"],"samples":result["samples"],"15m_results":result["15m_results"],"1m_results":result["1m_results"]},indent=2))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
