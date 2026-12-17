"""Regression: latest completed US breadth, exact counts, source and version separation."""
import copy
import csv
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import us_market_breadth as breadth
from scores import score_group, signal
from quality import evaluate
from global_history import reconstruct
from us_breadth_history import read_source, load_archive


def clock(s):
    return dt.datetime.fromisoformat(s+"+00:00")


def payloads(d="2026-12-16", generated="2026-12-17T13:30:00+00:00"):
    meta={"generated_at":generated,"universe":"S&P 500","data_source":"Yahoo Finance (yfinance)"}
    ma={20:112,50:147,200:226}
    daily={"metadata":dict(meta,total_stocks_analyzed=503),"data":{
        "date":d,"advances_declines":{"advances":304,"declines":198,"unchanged":1,"total_stocks":503},
        "volume_metrics":{"excluded_tickers":[]},
        "moving_averages":{f"above_{n}_day_ma":{"count":c,"percentage":breadth.pct(c,503)} for n,c in ma.items()}}}
    hist={"metadata":dict(meta,total_stocks=503,moving_average_periods=[20,50,200]),
          "data":[{"date":"2026-12-09","ma_50":{"percentage_above":58.65}},
                  {"date":d,**{f"ma_{n}":{"count_above":c,"percentage_above":breadth.pct(c,503)} for n,c in ma.items()}}]}
    return daily,hist


def encode(x):
    return json.dumps(x,separators=(",",":")).encode()


class Source:
    def __init__(self,now,daily,hist):
        self.now=now
        self.daily=daily
        self.hist=hist
        self.requests=0
    def get(self,url):
        self.requests+=1
        return encode(self.daily if url==breadth.DAILY else self.hist),self.now


class USBreadthTests(unittest.TestCase):
    def setUp(self):
        self.now=clock("2026-12-17T14:15:00")
        self.d,self.h=payloads()
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
    def record(self,d=None,h=None,now=None):
        now=now or self.now
        return breadth.parse_pair(encode(d or self.d),encode(h or self.h),now,now,now)

    def test_verified_actual_values_and_signal(self):
        r=self.record()
        self.assertEqual(r["date"],"2026-12-16")
        self.assertEqual(r["ma50"],{"above":147,"total":503,"pct":29.22})
        self.assertEqual(r["risk_signal"],70.78)
        self.assertEqual(r["ma50_change_5d_pp"],-29.43)
        self.assertFalse(r["source_official"])

    def test_different_vendor_or_counts_not_accepted(self):
        self.h["metadata"]["universe"]="Nasdaq 100"
        with self.assertRaisesRegex(ValueError,"universe"):self.record()
        self.d,self.h=payloads()
        self.h["data"][-1]["ma_50"]["percentage_above"]=29.21
        with self.assertRaisesRegex(ValueError,"disagree_ma50"):self.record()

    def test_bad_arithmetic_not_accepted_even_when_same_vendor_consistent(self):
        self.d["data"]["moving_averages"]["above_50_day_ma"]["percentage"]=20.0
        self.h["data"][-1]["ma_50"]["percentage_above"]=20.0
        with self.assertRaisesRegex(ValueError,"percentage_mismatch"):self.record()

    def test_missing_comparable_members_not_safe(self):
        self.d["data"]["advances_declines"]["declines"]=100
        with self.assertRaisesRegex(ValueError,"population|universe"):self.record()

    def test_intraday_or_future_publication_blocked(self):
        d,h=payloads("2026-12-17",generated="2026-12-17T15:00:00+00:00")
        with self.assertRaisesRegex(ValueError,"expected_completed"):self.record(d,h,clock("2026-12-17T15:01:00"))
        d,h=payloads(generated="2026-12-16T20:59:59+00:00")
        with self.assertRaisesRegex(ValueError,"timing"):self.record(d,h)
        d,h=payloads(generated="2026-12-17T14:16:00+00:00")
        with self.assertRaisesRegex(ValueError,"timing"):self.record(d,h)

    def test_cache_once_and_stale_withheld(self):
        source=Source(self.now,self.d,self.h)
        result=breadth.refresh(self.root,lambda:self.now,source)
        self.assertEqual((result["status"],result["requests"]),("ok",2))
        raw=(self.root/breadth.LEDGER).read_bytes()
        source2=Source(self.now,{}, {})
        cached=breadth.refresh(self.root,lambda:self.now,source2)
        self.assertEqual((cached["capture_status"],source2.requests),("cached",0))
        self.assertEqual((self.root/breadth.LEDGER).read_bytes(),raw)
        next_due=clock("2026-12-17T21:16:00")
        previous=Source(next_due,self.d,self.h)
        stale=breadth.refresh(self.root,lambda:next_due,previous)
        self.assertEqual(stale["status"],"unavailable")
        self.assertEqual(stale["date"],"2026-12-16")
        self.assertEqual(stale["expected_us_session"],"2026-12-17")
        self.assertEqual(previous.requests,2)
        self.assertEqual((self.root/breadth.LEDGER).read_bytes(),raw)

    def test_audit_tamper_is_withheld(self):
        r=self.record()
        wrong=copy.deepcopy(r)
        wrong["sources"]["daily"]["response_sha256"]="x"*64
        with self.assertRaisesRegex(ValueError,"digest"):breadth.verify_record(wrong,self.now)
        wrong=copy.deepcopy(r)
        wrong["risk_signal"]=0
        with self.assertRaisesRegex(ValueError,"signal"):breadth.verify_record(wrong,self.now)

    def test_quality_rejects_ratio_and_previous_day(self):
        m=breadth.metric(self.record(),"2026-12-16","cached",now=self.now)
        data={"updated_utc":self.now.isoformat(),"metrics":{"breadth":m}}
        self.assertEqual(evaluate(data,{},self.now.date())["metrics"]["breadth"]["quality"],"pass")
        data["updated_utc"]=clock("2026-12-17T21:16:00").isoformat()
        self.assertEqual(evaluate(data,{},self.now.date())["metrics"]["breadth"]["quality"],"blocked")
        ratio={"value":0.35,"date":"2026-12-16","status":"ok","unit":"SOX/NDX"}
        q=evaluate({"updated_utc":self.now.isoformat(),"metrics":{"breadth":ratio}}, {}, self.now.date())
        self.assertEqual(q["metrics"]["breadth"]["quality"],"blocked")
        self.assertIsNone(signal("breadth",{"breadth":ratio}))

    def test_all_seven_contribute_100_percent(self):
        rows=[{"date":(dt.date(2026,8,1)+dt.timedelta(days=i)).isoformat(),"value":4+i/100} for i in range(81)]
        m={"hy":{"value":4},"ig":{"value":1},"vix":{"value":25},"indices":{"drawdown_pct":10},
           "nfci":{"value":0},"us10y":{"value":rows[-1]["value"],"date":rows[-1]["date"],"history":rows},
           "breadth":breadth.metric(self.record(),"2026-12-16","cached",now=self.now)}
        q={"metrics":{k:{"quality":"pass"} for k in m}}
        g=score_group("global",m,q)
        self.assertEqual(g["coverage"],1)
        b=next(c for c in g["components"] if c["metric"]=="breadth")
        self.assertEqual((b["weight"],b["signal"],b["raw_value"]),(10,70.78,29.22))
        q["metrics"]["breadth"]["quality"]="blocked"
        self.assertEqual(score_group("global",m,q)["coverage"],.9)

    def test_historical_exact_us_index_date_not_old_observation(self):
        factors={k:{"history":[{"date":"2024-01-02","value":v}]} for k,v in
                 [("hy",4),("ig",1),("vix",25),("nfci",0)]}
        index=[{"date":"2022-12-30","value":90},{"date":"2024-01-02","value":100},{"date":"2024-01-03","value":99}]
        rows=reconstruct(["2024-01-02","2024-01-03"],factors,index,[{"date":"2024-01-02","value":40}])
        a,b=[[c for c in r["components"] if c["metric"]=="breadth"][0] for r in rows]
        self.assertEqual((a["eligible"],a["signal"],a["observed_date"]),(True,60,"2024-01-02"))
        self.assertFalse(b["eligible"])
        self.assertIsNone(b["signal"])

    def test_invalid_historical_csv(self):
        hdr="date,above_50_day,above_100_day,above_150_day,above_200_day\n"
        for bad in ["2024-01-02,nan,1,1,1\n","2024-01-02,101,1,1,1\n",
                    "2024-01-02,40,1,1,1\n2024-01-02,40,1,1,1\n"]:
            with self.assertRaises(ValueError):read_source((hdr+bad).encode())
        self.assertIsNone(load_archive(self.root))

    def test_actual_archive_hash_and_complete_panel_summary(self):
        archive=load_archive(breadth.ROOT)
        self.assertIsNotNone(archive)
        review=json.loads((breadth.ROOT/"docs/us_breadth_source_review.json").read_bytes())
        self.assertEqual(archive["rows_sha256"],review["archive_rows_sha256"])
        self.assertEqual(review["matched_panel_sessions"],review["panel_sessions"])
        self.assertGreaterEqual(review["overlap_days"],100)
        self.assertFalse(archive["point_in_time_certified"])


if __name__=="__main__":
    unittest.main()
