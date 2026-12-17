"""Independent, actual-time Taiwan pre-open selloff warning capture.

The existing selloff rule is unchanged. Run before the longer radar/forward
jobs and from a lightweight Pages workflow. A completed, dated US session
and 20 official Taiwan closes are required; never manufacture a pre-open
record after the deadline. Successful daily records are immutable.
"""
import datetime as dt
import hashlib
import json
import os
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import taiwan_crash_watch as watch

ROOT = watch.ROOT
STATUS = ROOT / "docs/taiwan_premarket_status.json"
PROTOCOL = ROOT / "docs/taiwan_premarket_capture_protocol.json"
RECORDS = ROOT / "storage/premarket/records"
SNAPSHOT = ROOT / "docs/data.json"
ARCHIVE = ROOT / "storage/historical_taiex_close.json"
VERSION = "premarket_capture_v2"
# Leave time for the actual Git commit and publication before 09:00.
CAPTURE_CUTOFF = dt.time(8, 57)
MAX_REQUESTS = 6  # 2 monthly TWSE reports + two bounded attempts per US ticker
UTC = dt.timezone.utc


def utcnow():
    return dt.datetime.now(UTC)


def read(path):
    return json.loads(path.read_bytes())


def canonical(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def is_sha256(s):
    return isinstance(s, str) and len(s) == 64 and all(c in "0123456789abcdef" for c in s)


def stamp(s):
    v = dt.datetime.fromisoformat(s)
    if v.tzinfo is None:
        raise ValueError("missing_timezone")
    return v


def atomic(path, obj, once=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(canonical(obj))
    try:
        if once:
            try:
                os.link(temp, path)
            except FileExistsError:
                return False
        else:
            os.replace(temp, path)
        return True
    finally:
        temp.unlink(missing_ok=True)


def local_at(day, clock):
    return dt.datetime.combine(dt.date.fromisoformat(day), clock, watch.TAIPEI)


def target_context(now, days):
    """Target the next not-yet-open official Taiwan session.

    On ordinary days the earliest valid time is 04:15 (US daylight time) / 05:15 (US standard time) Taipei, when the
    *required* preceding US session has completed. On long weekends/US
    holidays the previous Taiwan close may already be the last required
    input, so an earlier genuinely prospective capture is allowed.
    """
    local = now.astimezone(watch.TAIPEI)
    day = local.date()
    if day not in days:
        raise ValueError("official_TWSE_calendar_not_available")
    target = day if local.time() < watch.OPEN else day + watch.ONE_DAY
    while target in days and not days[target]:
        target += watch.ONE_DAY
    if target not in days:
        raise ValueError("next_official_TWSE_session_not_available")
    session = target.isoformat()
    opened = local_at(session, watch.OPEN)
    deadline = local_at(session, CAPTURE_CUTOFF)
    tw_days = watch.sessions_through(target - watch.ONE_DAY, 20, days)
    # Determine what US session MUST be available before the target opens,
    # not simply whatever old session was available when the job started.
    us_day = watch.expected_us_session(opened)
    previous = watch.expected_us_session(opened, before=us_day) if us_day else None
    if len(tw_days) != 20 or not us_day or not previous:
        raise ValueError("required_TWSE_or_US_calendar_incomplete")
    earliest = max(watch.us_available_at(us_day), local_at(tw_days[-1], watch.CLOSE_REPORT))
    state = ("waiting_completed_sources" if now < earliest else
             "capture_deadline_passed" if now >= deadline else "eligible")
    return {"target_session": session, "tw_dates": tw_days, "us_date": us_day,
            "previous_us_date": previous, "earliest": earliest,
            "deadline": deadline, "open": opened, "state": state}


class Fetcher:
    def __init__(self, clock=utcnow):
        self.clock = clock
        self.requests = 0

    def get(self, url):
        if self.requests >= MAX_REQUESTS:
            raise RuntimeError("premarket_request_budget_exhausted")
        self.requests += 1
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 GlobalRiskRadar-Premarket",
            "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            if resp.status != 200:
                raise ValueError("invalid_http_status")
            raw = resp.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("response_over_2MB")
        return raw, {"source_url": url, "response_sha256": sha(raw),
                     "known_at_utc": self.clock().astimezone(UTC).isoformat()}


def closing_inputs(context, now, source, snapshot, historical):
    needed = set(context["tw_dates"])
    closes, provenance = {}, {}
    # The frozen official historical archive provides fallback for older
    # dates. The current official history was already dated and validated
    # by the regular collector; do not use Yahoo values for Taiwan closes.
    for row in historical.get("records", []):
        day = row.get("date")
        if (day in needed and row.get("provider") == "TWSE"
                and row.get("unit") == "index_points" and watch.positive(row.get("value"))
                and str(row.get("source_url", "")).startswith(watch.FMTQIK+"?")
                and is_sha256(row.get("source_sha256"))):
            closes[day] = float(row["value"])
            provenance[day] = {"kind": "official_historical_archive",
                               "source_url": row.get("source_url"),
                               "source_sha256": row.get("source_sha256")}
    m = snapshot.get("metrics", {}).get("taiex", {})
    try:
        snapshot_at = stamp(snapshot["updated_utc"])
    except (KeyError, TypeError, ValueError):
        snapshot_at = None
    official = m.get("official_sources", {}).get("tw_price", {})
    if (snapshot_at is not None and snapshot_at <= now and m.get("provider") == "TWSE"
            and official.get("provider") == "TWSE" and m.get("status") == "ok"
            and str(official.get("source_url", "")).startswith(watch.FMTQIK+"?")):
        for day, value in m.get("official_history", []):
            if day in needed and watch.positive(value) is not None:
                closes[day] = float(value)
                provenance[day] = {"kind": "validated_official_history",
                                   "known_at_utc": snapshot_at.astimezone(UTC).isoformat(),
                                   "source_url": watch.url(watch.FMTQIK,response="json",
                                        date=day[:7].replace("-","")+"01")}
    # At most two distinct months for a 20-session window in ordinary
    # conditions; use the same global request cap if a holiday spans more.
    for month in sorted({d[:7] for d in needed-set(closes)}):
        if source.requests >= MAX_REQUESTS - 2:
            break
        uri = watch.url(watch.FMTQIK, response="json", date=month.replace("-", "")+"01")
        raw, evidence = source.get(uri)
        table = watch.fmtqik_month(json.loads(raw), month)
        for d in needed:
            if d in table:
                closes[d] = table[d]["value"]
                provenance[d] = {"kind": "official_dated_response", **evidence}
    missing = sorted(needed-set(closes))
    if missing:
        raise ValueError("missing_official_TWSE_closes:"+",".join(missing))
    return [{"date": d, "value": closes[d], **provenance[d]} for d in context["tw_dates"]]


def us_input(context, symbol, source):
    label = "%5ESOX" if symbol == "^SOX" else symbol
    # Same public vendor and exchange timezone as the existing rule.
    # On source/schema/date failure only, try the second documented host.
    errors = []
    for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
        try:
            uri = watch.url("https://"+host+"/v8/finance/chart/"+label, range="1mo", interval="1d")
            raw, evidence = source.get(uri)
            rows = watch.us_prices(json.loads(raw), symbol)
            d, prev = context["us_date"], context["previous_us_date"]
            change = watch.us_change(rows, d, prev)
            if change is None:
                raise ValueError("expected_completed_US_sessions_missing")
            return {"symbol":symbol,"date":d,"previous_date":prev,"close":rows[d],
                    "previous_close":rows[prev],"value":change,"provider":"Yahoo Finance 非官方",**evidence}
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, OSError, RuntimeError) as exc:
            errors.append(host+":"+type(exc).__name__+":"+str(exc)[:110])
    raise ValueError(symbol+" unavailable: "+"; ".join(errors))


def verify_record(record, days, now):
    session = record["date"]
    captured = stamp(record["captured_at"])
    started = stamp(record["started_at_utc"])
    context = target_context(captured, days)
    if (record["capture_version"] != VERSION or record["rule_version"] != watch.RULE_VERSION
            or record["status"] not in ("clear","alert") or context["target_session"] != session
            or context["state"] != "eligible" or started < context["earliest"]
            or started > captured or captured > now or record["us_date"] != context["us_date"]
            or record["target_open_taipei"] != context["open"].isoformat()
            or record["capture_deadline_taipei"] != context["deadline"].isoformat()
            or record["earliest_eligible_at_taipei"]!=context["earliest"].astimezone(watch.TAIPEI).isoformat()
            or record["not_a_trading_instruction"] is not True):
        raise ValueError("premarket_record_identity_or_clock_invalid")
    inputs = record["taiwan_close_inputs"]
    if [x["date"] for x in inputs] != context["tw_dates"] or sha(canonical(inputs)) != record["taiwan_inputs_sha256"]:
        raise ValueError("premarket_TWSE_input_dates_or_hash_invalid")
    closes = {}
    for x in inputs:
        if (not watch.positive(x["value"]) or not str(x.get("source_url","")).startswith(watch.FMTQIK+"?")
                or x["kind"] not in ("official_historical_archive","validated_official_history","official_dated_response")):
            raise ValueError("premarket_TWSE_input_invalid")
        if x["kind"] == "official_historical_archive" and not is_sha256(x.get("source_sha256")):
            raise ValueError("invalid_TWSE_archive_hash")
        if x["kind"] == "official_dated_response" and not is_sha256(x.get("response_sha256")):
            raise ValueError("invalid_TWSE_response_hash")
        if x["kind"] != "official_historical_archive" and stamp(x["known_at_utc"]) > captured:
            raise ValueError("TWSE_source_time_after_capture")
        closes[x["date"]] = x["value"]
    tw = watch.taiwan_features(closes, context["tw_dates"])
    if tw != record["taiwan"]:
        raise ValueError("premarket_TWSE_features_mismatch")
    for key,symbol in (("sox","^SOX"),("tsm","TSM")):
        x=record[key]
        host=urlparse(x["source_url"]).hostname
        if (x["symbol"] != symbol or x["date"] != context["us_date"] or x["previous_date"] != context["previous_us_date"]
                or host not in ("query1.finance.yahoo.com","query2.finance.yahoo.com")
                or not watch.positive(x["close"]) or not watch.positive(x["previous_close"])
                or x["value"] != watch.pct(x["close"],x["previous_close"])
                or not context["earliest"] <= stamp(x["known_at_utc"]) <= captured
                or x["provider"]!="Yahoo Finance 非官方"
                or not is_sha256(x["response_sha256"])):
            raise ValueError("premarket_US_input_invalid:"+key)
    expected="alert" if watch.warning(tw,record["sox"]["value"],record["tsm"]["value"]) else "clear"
    if record["status"] != expected:
        raise ValueError("premarket_rule_mismatch")
    return record


def load_records(root, days, now):
    records={}
    for path in sorted((root/"storage/premarket/records").glob("*.json")):
        r=verify_record(read(path),days,now)
        if path.stem!=r["date"] or r["date"] in records:
            raise ValueError("premarket_duplicate_record")
        records[r["date"]]=r
    return records


def latest_record(root=ROOT, days=None, now=None):
    records=load_records(root,days if days is not None else watch.calendar(),now or utcnow())
    return records[max(records)] if records else None


def capture(context, now, days, source, snapshot, historical, clock):
    tw_rows=closing_inputs(context,now,source,snapshot,historical)
    tw=watch.taiwan_features({x["date"]:x["value"] for x in tw_rows},context["tw_dates"])
    sox=us_input(context,"^SOX",source)
    tsm=us_input(context,"TSM",source)
    completed=clock()
    if completed>=context["deadline"] or completed<now:
        raise ValueError("capture_finished_after_safe_premarket_deadline")
    result={"capture_version":VERSION,"rule_version":watch.RULE_VERSION,
            "date":context["target_session"],"started_at_utc":now.astimezone(UTC).isoformat(),
            "captured_at":completed.astimezone(UTC).isoformat(),
            "target_open_taipei":context["open"].isoformat(),
            "capture_deadline_taipei":context["deadline"].isoformat(),
            "earliest_eligible_at_taipei":context["earliest"].astimezone(watch.TAIPEI).isoformat(),
            "taiwan":tw,"taiwan_close_inputs":tw_rows,"taiwan_inputs_sha256":sha(canonical(tw_rows)),
            "us_date":context["us_date"],"sox":sox,"tsm":tsm,
            "github_run_id":os.getenv("GITHUB_RUN_ID","local"),
            "status":"alert" if watch.warning(tw,sox["value"],tsm["value"]) else "clear",
            "not_a_trading_instruction":True}
    return verify_record(result,days,completed)


def run(root=ROOT, clock=utcnow, days=None, source=None):
    days=days if days is not None else watch.calendar()
    now=clock()
    source=source if source is not None else Fetcher(clock)
    status_path=root/"docs/taiwan_premarket_status.json"
    context=target_context(now,days)
    target=context["target_session"]
    records=load_records(root,days,now)
    created=False
    state=context["state"]
    errors=[]
    if target in records:
        state="captured"
    elif state=="eligible":
        try:
            r=capture(context,now,days,source,
                read(root/"docs/data.json"),read(root/"storage/historical_taiex_close.json"),clock)
            created=atomic(root/"storage/premarket/records"/(target+".json"),r,once=True)
            records=load_records(root,days,clock())
            state="captured"
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, OSError, RuntimeError) as exc:
            state="capture_incomplete"
            errors.append(type(exc).__name__+":"+str(exc)[:400])
    local=clock().astimezone(watch.TAIPEI)
    today=local.date().isoformat()
    protocol=read(root/"docs/taiwan_premarket_capture_protocol.json")
    first=protocol["first_expected_session"]
    missed=[d.isoformat() for d,opened in sorted(days.items()) if opened and
            first<=d.isoformat()<=today and local_at(d.isoformat(),watch.OPEN)<=local
            and d.isoformat() not in records]
    report={"schema_version":1,"capture_version":VERSION,"rule_version":watch.RULE_VERSION,
        "checked_at_utc":clock().astimezone(UTC).isoformat(),"state":state,
        "target_session":target,"today":today,"today_trading_day":days.get(local.date()),
        "earliest_eligible_at_taipei":context["earliest"].astimezone(watch.TAIPEI).isoformat(),
        "capture_deadline_taipei":context["deadline"].isoformat(),
        "target_open_taipei":context["open"].isoformat(),"required_us_session":context["us_date"],
        "latest":records[max(records)] if records else None,"records":len(records),
        "missed_sessions_since_activation":missed,"requests":source.requests,
        "errors":errors,"schedule_delivery_guaranteed":False,
        "note":"Actual pre-open capture only; no after-open backfill or trading authorization."}
    # Do not churn the repository on repeated no-op scheduled runs.
    old=read(status_path) if status_path.exists() else {}
    comparable=lambda x:{k:v for k,v in x.items() if k not in ("checked_at_utc","requests")}
    if comparable(old)!=comparable(report):
        atomic(status_path,report)
    print("PREMARKET_CAPTURE",state,target,"requests",source.requests,
          "new_record",created,"errors",errors,flush=True)
    return report,created


if __name__=="__main__":
    try:
        run()
    except (ValueError,KeyError,TypeError,IndexError,AttributeError,OverflowError,OSError,RuntimeError) as exc:
        atomic(STATUS,{"schema_version":1,"capture_version":VERSION,"rule_version":watch.RULE_VERSION,
            "state":"audit_failed","checked_at_utc":utcnow().isoformat(),
            "errors":[type(exc).__name__+":"+str(exc)[:400]],"latest":None,
            "schedule_delivery_guaranteed":False})
        print("PREMARKET_CAPTURE audit_failed",type(exc).__name__,str(exc)[:180],flush=True)
        raise SystemExit(1)
