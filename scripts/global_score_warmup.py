"""Fetch only pre-window FRED observations for descriptive global v3 warmup.

Keep the existing certified/research archives untouched. These observations
are from the existing FRED account's public statistical series, not a PIT
vintage certification, and never enter the Taiwan research/forward model.
"""
import datetime as dt
import hashlib
import json
import math
import os
import urllib.parse
import urllib.request
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
ARCHIVE=Path("storage/global_score_warmup.json")
ATTEMPT=Path("storage/global_score_warmup_attempt.json")
SERIES={"us10y":("DGS10","2023-06-01",80),"nfci":("NFCI","2023-10-01",1)}


def parse(raw, start, stop):
    obj=json.loads(raw)
    if obj.get("error_code"):
        raise ValueError("FRED_response_error")
    rows=[];seen=set()
    for x in obj["observations"]:
        date=x["date"]
        if dt.date.fromisoformat(date).isoformat()!=date or not start<=date<=stop or date in seen:
            raise ValueError("warmup_observation_date_invalid")
        seen.add(date)
        if x.get("value") in (None,".",""):
            continue
        value=float(x["value"])
        if not math.isfinite(value):
            raise ValueError("warmup_value_not_finite")
        rows.append({"date":date,"value":value})
    if rows!=sorted(rows,key=lambda x:x["date"]):
        raise ValueError("warmup_dates_unsorted")
    return rows


def validate(obj, factors):
    if obj["schema_version"]!=1 or obj["point_in_time_certified"] is not False or set(obj["series"])!=set(SERIES):
        raise ValueError("warmup_archive_schema")
    for k,(sid,start,min_count) in SERIES.items():
        e=obj["series"][k];rows=e["history"];dates=[p["date"] for p in rows]
        first=factors[k]["history"][0]["date"]
        end=(dt.date.fromisoformat(first)-dt.timedelta(days=1)).isoformat()
        if (e["series_id"]!=sid or e["source_url"]!="https://fred.stlouisfed.org/series/"+sid
                or e["start"]!=start or e["end"]!=end or len(rows)<min_count or dates!=sorted(set(dates))
                or any(not start<=p["date"]<first or dt.date.fromisoformat(p["date"]).isoformat()!=p["date"]
                       or type(p["value"]) not in (float,int) or not math.isfinite(p["value"])
                       for p in rows)
                or (dt.date.fromisoformat(first)-dt.date.fromisoformat(dates[-1])).days>7
                or not isinstance(e["response_sha256"],str) or len(e["response_sha256"])!=64
                or any(c not in "0123456789abcdef" for c in e["response_sha256"])):
            raise ValueError("warmup_incomplete_or_overlaps_existing_archive:"+k)
    return obj


def ensure(factors,root=ROOT):
    path=root/ARCHIVE
    if path.exists():
        try:
            return validate(json.loads(path.read_bytes()),factors)
        except (OSError,ValueError,KeyError,TypeError):
            print("GLOBAL_WARMUP persisted archive failed validation; withhold it",flush=True)
            return None
    key=os.environ.get("FRED_API_KEY","").strip()
    if not key:
        print("GLOBAL_WARMUP no stored archive or FRED key; leave early factors missing")
        return None
    # A source failure may be transient, but do not spend the two extra
    # FRED requests every hour. Retry at most once per UTC day.
    attempt=root/ATTEMPT
    today=dt.datetime.now(dt.timezone.utc).date().isoformat()
    if attempt.exists():
        try:
            if json.loads(attempt.read_bytes()).get("attempt_date_utc")==today:
                print("GLOBAL_WARMUP already attempted today; retain missing early factors",flush=True)
                return None
        except (OSError,ValueError):
            pass
    attempt.write_text(json.dumps({"attempt_date_utc":today,"note":"At most once per UTC day; pre-window research only"}))
    obj={"schema_version":1,"point_in_time_certified":False,
         "scope":"Pre-window descriptive FRED observations only; no changes to existing rows","series":{}}
    try:
        for k,(sid,start,_) in SERIES.items():
            stop=(dt.date.fromisoformat(factors[k]["history"][0]["date"])-dt.timedelta(days=1)).isoformat()
            params={"series_id":sid,"api_key":key,"file_type":"json","observation_start":start,"observation_end":stop}
            # Never print request URLs or exception strings containing the secret.
            req=urllib.request.Request("https://api.stlouisfed.org/fred/series/observations?"+urllib.parse.urlencode(params),
                                       headers={"User-Agent":"GlobalRiskRadar research"})
            with urllib.request.urlopen(req,timeout=15) as r:
                raw=r.read(500001)
            if len(raw)>500000:raise ValueError("FRED_warmup_response_too_large")
            obj["series"][k]={"series_id":sid,"source_url":"https://fred.stlouisfed.org/series/"+sid,
                             "start":start,"end":stop,"retrieved_at_utc":dt.datetime.now(dt.timezone.utc).isoformat(),
                             "response_sha256":hashlib.sha256(raw).hexdigest(),"history":parse(raw,start,stop)}
        validate(obj,factors)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
        print("GLOBAL_WARMUP source unavailable:",type(exc).__name__,"; no synthetic replacement",flush=True)
        return None
    path.write_text(json.dumps(obj,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n")
    print("GLOBAL_WARMUP verified",{k:len(v["history"]) for k,v in obj["series"].items()},flush=True)
    return obj


def merge(factors,obj):
    if not obj:return factors
    validate(obj,factors)
    out=dict(factors)
    for k in SERIES:
        out[k]=dict(factors[k],history=obj["series"][k]["history"]+factors[k]["history"])
    return out
