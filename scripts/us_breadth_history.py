"""Build a fixed, source-limited research archive and an overlap audit.

The Third Moment historical series has a published date-specific index
membership methodology. Keep it separate from DeanFi's current-membership
historical series and live observations. They measure the same SMA50 concept,
but do NOT splice, assert equality, or treat the archive as PIT certified.
"""
import argparse
import bisect
import csv
import datetime as dt
import io
import json
import math
import statistics
import urllib.request
from pathlib import Path
from us_market_breadth import digest, sha_ok, number

ROOT=Path(__file__).resolve().parents[1]
HISTORY=Path("storage/us_breadth_history.json")
REVIEW=Path("docs/us_breadth_source_review.json")
URL="https://analytics.thirdmoment.io/api/models/us-market-breadth.csv?index=sp500"
PAGE="https://analytics.thirdmoment.io/models/us-market-breadth"
DEAN_URL="https://raw.githubusercontent.com/DeanFinancials/deanfi-data/main/advance-decline/ma_percentage_historical.json"
ARCHIVE_ID="sp500_sma50_thirdmoment_descriptive"
MIN_DATE="2023-10-30"


def rows_digest(rows):
    return digest(json.dumps(rows,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode())


def valid_date(s):
    return dt.date.fromisoformat(s).isoformat()==s


def read_source(raw):
    reader=csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if reader.fieldnames!=["date","above_50_day","above_100_day","above_150_day","above_200_day"]:
        raise ValueError("unexpected_historical_breadth_schema")
    rows=[]
    for r in reader:
        d=r["date"];v=float(r["above_50_day"])
        if not valid_date(d) or not math.isfinite(v) or not 0<=v<=100:
            raise ValueError("invalid_historical_breadth_value")
        rows.append({"date":d,"value":v})
    dates=[r["date"] for r in rows]
    if not rows or dates!=sorted(set(dates)):
        raise ValueError("duplicate_or_unsorted_historical_breadth_dates")
    return rows


def build(raw, dean, retrieved, comparison_retrieved, index, panel):
    all_rows=read_source(raw)
    expected_latest=dt.datetime.fromisoformat(retrieved).date().isoformat()
    if all_rows[-1]["date"]>expected_latest:
        raise ValueError("future_archive_date")
    rows=[r for r in all_rows if MIN_DATE<=r["date"]<=expected_latest]
    meta={"archive_id":ARCHIVE_ID,"schema_version":1,"scope":"S&P 500",
          "measure":"sp500_above_sma50","unit":"%","source_url":URL,"methodology_url":PAGE,
          "source":"Third Moment Analytics（來源標示 TradingView）",
          "retrieved_at_utc":retrieved,"response_sha256":digest(raw),
          "source_membership_method":"Publisher states date-specific index membership; not independently audited.",
          "full_source_first_date":all_rows[0]["date"],"full_source_last_date":all_rows[-1]["date"],
          "point_in_time_certified":False,"rows_sha256":rows_digest(rows),"rows":rows}
    by={r["date"]:r["value"] for r in rows}
    index_dates=[r["date"] for r in index]
    needed=[]
    for session in panel:
        i=bisect.bisect_right(index_dates,session)-1
        if i<0 or (dt.date.fromisoformat(session)-dt.date.fromisoformat(index_dates[i])).days>7:
            raise ValueError("index_reference_missing")
        needed.append(index_dates[i])
    d=json.loads(dean)
    if (d["metadata"]["universe"]!="S&P 500" or d["metadata"]["data_source"]!="Yahoo Finance (yfinance)"):
        raise ValueError("comparison_universe_mismatch")
    other={r["date"]:r["ma_50"]["percentage_above"] for r in d["data"]}
    if len(other)!=len(d["data"]) or not all(number(v) and 0<=v<=100 for v in other.values()):
        raise ValueError("invalid_comparison_history")
    overlap=[{"date":k,"historical_pct":by[k],"current_membership_pct":other[k]}
             for k in sorted(by.keys()&other.keys())]
    a=[r["historical_pct"] for r in overlap]
    b=[r["current_membership_pct"] for r in overlap]
    if len(a)<100:raise ValueError("insufficient_overlap_for_source_review")
    diffs=[abs(x-y) for x,y in zip(a,b)]
    review={"schema_version":1,"historical_archive_id":ARCHIVE_ID,
            "archive_source_url":URL,"archive_retrieved_at_utc":retrieved,
            "archive_response_sha256":digest(raw),"archive_rows_sha256":rows_digest(rows),
            "comparison_source_url":DEAN_URL,"comparison_retrieved_at_utc":comparison_retrieved,
            "comparison_response_sha256":digest(dean),
            "archive_range":[rows[0]["date"],rows[-1]["date"]],"archive_rows":len(rows),
            "panel_range":[panel[0],panel[-1]],"panel_sessions":len(panel),
            "distinct_required_us_dates":len(set(needed)),
            "matched_panel_sessions":sum(k in by for k in needed),
            "missing_required_us_dates":sorted(set(needed)-by.keys()),
            "overlap_days":len(overlap),"overlap_range":[overlap[0]["date"],overlap[-1]["date"]],
            "mean_absolute_pp_difference":round(statistics.mean(diffs),4),
            "max_absolute_pp_difference":round(max(diffs),4),
            "pearson_correlation":round(statistics.correlation(a,b),6),
            "comparison_records":overlap,
            "selection":"Use Third Moment only for the fixed descriptive three-year reconstruction; live v3 uses completed DeanFi records. No splicing or claim of identical values.",
            "methodology_limitations":["Both describe member prices above their own 50-day SMA. Historical vendor reports date-specific membership; DeanFi historical comparison uses its then-current roster.",
                "Different providers/membership and adjusted-price conventions can create differences. Latest daily and history JSON cross-check is within one provider, not independent verification.",
                "Reconstruction uses observation-date pairing, not release-time-certified PIT. Market breadth is S&P 500 participation, not every US-listed security."],
            "official_or_independent_validation_passed":False}
    return meta,review


def load_archive(root=ROOT):
    p=root/HISTORY
    if not p.exists():
        return None
    a=json.loads(p.read_bytes())
    if (a["archive_id"]!=ARCHIVE_ID or a["source_url"]!=URL or a["measure"]!="sp500_above_sma50"
            or a["scope"]!="S&P 500" or a["point_in_time_certified"] is not False or
            not sha_ok(a["response_sha256"])):
        raise ValueError("invalid_breadth_historical_archive")
    rows=a["rows"]
    if a["rows_sha256"]!=rows_digest(rows):
        raise ValueError("breadth_archive_rows_hash_mismatch")
    dates=[r["date"] for r in rows]
    if not rows or dates!=sorted(set(dates)) or any(not valid_date(r["date"]) or not number(r["value"])
                                               or not 0<=r["value"]<=100 for r in rows):
        raise ValueError("invalid_breadth_historical_rows")
    return a


def get(url):
    req=urllib.request.Request(url,headers={"User-Agent":"GlobalRiskRadar research"})
    with urllib.request.urlopen(req,timeout=15) as r:
        raw=r.read(1000001)
    if len(raw)>1000000:raise ValueError("oversized_breadth_historical_response")
    return raw,dt.datetime.now(dt.timezone.utc).isoformat()


def saved(path):
    p=Path(path)
    return p.read_bytes(),dt.datetime.fromtimestamp(p.stat().st_mtime,dt.timezone.utc).isoformat()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source-csv")
    p.add_argument("--comparison-json")
    args=p.parse_args()
    raw,retrieved=saved(args.source_csv) if args.source_csv else get(URL)
    dean,comp_at=saved(args.comparison_json) if args.comparison_json else get(DEAN_URL)
    index=json.loads((ROOT/"storage/historical_nasdaq100.json").read_bytes())["history"]
    panel=[r["date"] for r in json.loads((ROOT/"storage/phase4_publication_aware_panel.json").read_bytes())["rows"]]
    archive,review=build(raw,dean,retrieved,comp_at,index,panel)
    for rel,obj in ((HISTORY,archive),(REVIEW,review)):
        (ROOT/rel).write_text(json.dumps(obj,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n")
    print("US_BREADTH_HISTORY",{k:review[k] for k in ("archive_rows","matched_panel_sessions","panel_sessions","overlap_days","mean_absolute_pp_difference","max_absolute_pp_difference","pearson_correlation")})


if __name__=="__main__":
    main()
