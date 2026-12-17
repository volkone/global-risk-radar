"""S&P 500 participation, actual completed-session observations only.

Live data: DeanFi public JSON derived from Yahoo Finance (not exchange
certification). Two published datasets from the SAME provider must agree.
Store the first accepted, dated observation; never issue an intraday value as
a daily close or replace a missing market-breadth factor with SOX/NDX.
"""
import datetime as dt
import hashlib
import json
import math
import os
import tempfile
import urllib.request
from pathlib import Path

import taiwan_crash_watch as clocks

ROOT = Path(__file__).resolve().parents[1]
LEDGER = Path("storage/us_breadth_live.json")
VERSION = "sp500_breadth_v1"
MEASURE = "sp500_above_sma50"
PROVIDER = "DeanFi / Yahoo Finance（非官方）"
SCOPE = "S&P 500 成分證券"
DAILY = "https://raw.githubusercontent.com/DeanFinancials/deanfi-data/main/advance-decline/daily_breadth.json"
MOVING = "https://raw.githubusercontent.com/DeanFinancials/deanfi-data/main/advance-decline/ma_percentage_historical.json"
SOURCE_PAGE = "https://github.com/DeanFinancials/deanfi-data"
WINDOWS = (20, 50, 200)
MIN_STOCK_COVERAGE = .98
MAX_REQUESTS = 2
UTC = dt.timezone.utc


def utcnow():
    return dt.datetime.now(UTC)


def timestamp(s):
    v = dt.datetime.fromisoformat(s)
    if v.tzinfo is None:
        raise ValueError("missing_timezone")
    return v


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def pct(n, total):
    return round(100 * n / total, 2)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def sha_ok(s):
    return isinstance(s, str) and len(s) == 64 and all(c in "0123456789abcdef" for c in s)


def day(s):
    result = dt.date.fromisoformat(s)
    if result.isoformat() != s:
        raise ValueError("invalid_date")
    return result


def exact_fields(m):
    # Counts are publisher-reported. An individual member's entire moving
    # average input series is not exposed; do not label this official/PIT.
    count, total = m["above"], m["total"]
    return (type(count) is int and type(total) is int and 0 <= count <= total
            and total > 0 and number(m["pct"]) and m["pct"] == pct(count, total))


def verify_record(r, now):
    d = r["date"]
    observed = timestamp(r["captured_at_utc"])
    if (r["version"] != VERSION or r["measure"] != MEASURE or r["scope"] != SCOPE
            or r["provider"] != PROVIDER or r["source_official"] is not False
            or day(d).weekday() >= 5 or clocks.expected_us_session(observed) != d
            or observed > now or observed < clocks.us_available_at(d)):
        raise ValueError("invalid_breadth_date_scope_or_clock")
    members, total = r["members_reported"], r["stocks_with_latest_close"]
    move = r["advance_decline"]
    a, b, u = [move[k] for k in ("advances","declines","unchanged")]
    if (type(members) is not int or not 480 <= members <= 525 or type(total) is not int
            or not members * MIN_STOCK_COVERAGE <= total <= members
            or not all(type(v) is int and v >= 0 for v in (a,b,u))
            or not members * MIN_STOCK_COVERAGE <= a+b+u <= total
            or type(move["excluded_count"]) is not int
            or move["excluded_count"] != members-(a+b+u)):
        raise ValueError("breadth_universe_or_comparable_pairs_incomplete")
    for k in WINDOWS:
        m = r[f"ma{k}"]
        if m["total"] != total or not exact_fields(m):
            raise ValueError("breadth_count_percentage_mismatch")
    if r["risk_signal"] != round(100-r["ma50"]["pct"],2):
        raise ValueError("breadth_signal_mismatch")
    sources = r["sources"]
    if set(sources) != {"daily", "history"}:
        raise ValueError("breadth_source_pair_missing")
    for key,url in (("daily",DAILY),("history",MOVING)):
        s = sources[key]
        fetched, generated = timestamp(s["retrieved_at_utc"]), timestamp(s["generated_at_utc"])
        if (s["url"] != url or not sha_ok(s["response_sha256"])
                or not clocks.us_available_at(d) <= generated <= fetched <= observed):
            raise ValueError("breadth_source_timing_or_digest_invalid")
    if max(timestamp(s["retrieved_at_utc"]) for s in sources.values()) != observed:
        raise ValueError("breadth_capture_clock_mismatch")
    delta = r.get("ma50_change_5d_pp")
    prior = r.get("ma50_previous_5d")
    if delta is not None:
        if (not isinstance(prior,dict) or not number(prior.get("pct"))
                or not 0 <= prior["pct"] <= 100
                or not number(delta) or delta != round(r["ma50"]["pct"]-prior["pct"],2)):
            raise ValueError("breadth_change_mismatch")
        cursor = d
        for _ in range(5):
            cursor = clocks.expected_us_session(observed,before=cursor)
            if not cursor:
                raise ValueError("breadth_change_calendar_missing")
        if prior["date"] != cursor:
            raise ValueError("breadth_change_invalid_date")
    elif prior is not None:
        raise ValueError("breadth_change_incomplete")
    return r


def parse_pair(daily_raw, ma_raw, daily_at, ma_at, now):
    daily, hist = json.loads(daily_raw), json.loads(ma_raw)
    dm, hm = daily["metadata"], hist["metadata"]
    for m in (dm,hm):
        if m["universe"] != "S&P 500" or m["data_source"] != "Yahoo Finance (yfinance)":
            raise ValueError("unexpected_breadth_universe_or_provider")
    members = dm["total_stocks_analyzed"]
    if hm["total_stocks"] != members or hm["moving_average_periods"] != list(WINDOWS):
        raise ValueError("breadth_provider_population_mismatch")
    d = daily["data"]["date"]
    if not d or d != clocks.expected_us_session(now):
        raise ValueError("expected_completed_US_breadth_session_missing")
    rows = hist["data"]
    if not isinstance(rows,list) or not rows or len(rows)>2000:
        raise ValueError("breadth_history_invalid")
    dates = [r["date"] for r in rows]
    if dates != sorted(set(dates)) or dates[-1] != d:
        raise ValueError("breadth_history_not_same_completed_day")
    # The provider may publish an intraday row during the next session.
    # Reject the pair, rather than use that partial row (or an old day).
    latest = rows[-1]
    dc = daily["data"]["advances_declines"]
    total = dc["total_stocks"]
    excluded = daily["data"]["volume_metrics"]["excluded_tickers"]
    if (not isinstance(excluded,list) or len(set(excluded))!=len(excluded)
            or not all(isinstance(t,str) and t for t in excluded)):
        raise ValueError("invalid_excluded_members")
    values = {}
    for w in WINDOWS:
        m = daily["data"]["moving_averages"][f"above_{w}_day_ma"]
        h = latest[f"ma_{w}"]
        values[f"ma{w}"] = {"above":m["count"],"total":total,"pct":m["percentage"]}
        if m["count"]!=h["count_above"] or m["percentage"]!=h["percentage_above"]:
            raise ValueError(f"breadth_daily_history_disagree_ma{w}")
    captured = max(daily_at,ma_at)
    prior_date = d
    for _ in range(5):
        prior_date = clocks.expected_us_session(captured,before=prior_date)
        if prior_date is None:
            break
    prev = next((r for r in rows if r["date"]==prior_date),None)
    prior = None
    if prev:
        p = prev["ma_50"]["percentage_above"]
        if number(p) and 0<=p<=100:
            prior = {"date":prior_date,"pct":p}
    r = {"version":VERSION,"measure":MEASURE,"date":d,"scope":SCOPE,"provider":PROVIDER,
         "source_official":False,"captured_at_utc":captured.astimezone(UTC).isoformat(),
         "members_reported":members,"stocks_with_latest_close":total,**values,
         "advance_decline":{"advances":dc["advances"],"declines":dc["declines"],
                            "unchanged":dc["unchanged"],"excluded_count":len(excluded)},
         "risk_signal":round(100-values["ma50"]["pct"],2),
         "ma50_previous_5d":prior,
         "ma50_change_5d_pp":round(values["ma50"]["pct"]-prior["pct"],2) if prior else None,
         "sources":{"daily":{"url":DAILY,"response_sha256":digest(daily_raw),
                             "retrieved_at_utc":daily_at.astimezone(UTC).isoformat(),"generated_at_utc":dm["generated_at"]},
                    "history":{"url":MOVING,"response_sha256":digest(ma_raw),
                             "retrieved_at_utc":ma_at.astimezone(UTC).isoformat(),"generated_at_utc":hm["generated_at"]}},
         "source_limitations":"Same-vendor consistency, not independent security-level certification; denominator uses members with latest close (individual SMA eligibility not exposed)."}
    return verify_record(r,now)


def load_records(root, now):
    path = root/LEDGER
    if not path.exists():
        return {}
    obj=json.loads(path.read_bytes())
    if obj["version"]!=VERSION or not isinstance(obj["records"],list):
        raise ValueError("invalid_breadth_ledger")
    rows=obj["records"]
    dates=[r["date"] for r in rows]
    if dates!=sorted(set(dates)):
        raise ValueError("duplicate_or_unsorted_breadth_ledger")
    return {r["date"]:verify_record(r,now) for r in rows}


def save_once(root, record, now):
    rows=load_records(root,now)
    key=record["date"]
    if key in rows:
        return rows[key],False
    verify_record(record,now)
    rows[key]=record
    path=root/LEDGER
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as temp:
        tmp=Path(temp.name)
        temp.write((json.dumps({"version":VERSION,"records":[rows[k] for k in sorted(rows)]},
                               ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n").encode())
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)
    return record,True


class Fetcher:
    def __init__(self,clock=utcnow):
        self.clock=clock
        self.requests=0

    def get(self,url):
        if url not in (DAILY,MOVING) or self.requests>=MAX_REQUESTS:
            raise ValueError("invalid_breadth_source_or_budget")
        self.requests+=1
        req=urllib.request.Request(url,headers={"User-Agent":"GlobalRiskRadar research","Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=10) as response:
            if response.status!=200:
                raise ValueError("breadth_http_error")
            raw=response.read(500001)
        if len(raw)>500000:
            raise ValueError("breadth_response_too_large")
        return raw,self.clock()


def metric(record, expected, state, *, requests=0, error=None, now=None, rows=()):
    out={"status":"ok" if state in ("captured","cached") else "unavailable",
         "provider":PROVIDER,"scope":SCOPE,"unit":"%","breadth_version":VERSION,
         "breadth_measure":MEASURE,"source_url":SOURCE_PAGE,"expected_us_session":expected,
         "capture_status":state,"requests":requests,"request_limit":MAX_REQUESTS,
         "checked_at":(now or utcnow()).astimezone(UTC).isoformat(),
         "reason":error or "S&P 500 收盤站上 50 日均線比例；非交易所認證"}
    if record:
        out.update({"value":record["ma50"]["pct"],"date":record["date"],"market_breadth":record,
                    "history":[{"date":r["date"],"value":r["ma50"]["pct"]} for r in rows]})
    if state=="cached":
        out["cache_status"]="cached"
    if state not in ("captured","cached"):
        out["cache_status"]="stale" if record else "unavailable"
        out["last_error"]=error or "expected_completed_session_not_available"
    return out


def validate_metric(m, as_of):
    if (m["status"]!="ok" or m.get("cache_status")=="stale" or m.get("last_error")
            or m["breadth_version"]!=VERSION or m["breadth_measure"]!=MEASURE
            or m["unit"]!="%" or m["provider"]!=PROVIDER or m["scope"]!=SCOPE):
        raise ValueError("invalid_breadth_metric_scope")
    r=verify_record(m["market_breadth"],as_of)
    expected=clocks.expected_us_session(as_of)
    if (not expected or expected!=r["date"] or m["date"]!=r["date"] or
            m["expected_us_session"]!=expected or m["value"]!=r["ma50"]["pct"]):
        raise ValueError("breadth_not_latest_completed_session")
    return r


def refresh(root=ROOT, clock=utcnow, fetcher=None):
    """Called by the existing hourly radar; no separate schedule or poll."""
    now=clock()
    expected=clocks.expected_us_session(now)
    fetcher=fetcher or Fetcher(clock)
    previous=None
    rows={}
    try:
        rows=load_records(root,now)
        previous=rows[max(rows)] if rows else None
        if not expected:
            raise ValueError("US_trading_calendar_not_available")
        if expected in rows:
            out=metric(rows[expected],expected,"cached",now=now,rows=[rows[k] for k in sorted(rows)[-90:]])
        else:
            daily,at1=fetcher.get(DAILY)
            history,at2=fetcher.get(MOVING)
            complete=clock()
            record=parse_pair(daily,history,at1,at2,complete)
            record,created=save_once(root,record,complete)
            rows=load_records(root,complete)
            out=metric(record,record["date"],"captured" if created else "cached",
                       requests=fetcher.requests,now=complete,rows=[rows[k] for k in sorted(rows)[-90:]])
    except (OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError,IndexError,OverflowError) as exc:
        out=metric(previous,expected,"waiting" if expected else "audit_failed",
                   requests=fetcher.requests,error=type(exc).__name__+":"+str(exc)[:200],now=clock())
    print("US_BREADTH",out["capture_status"],out.get("date"),"expected",out["expected_us_session"],
          "requests",out["requests"],"ma50",out.get("value"),flush=True)
    return out
