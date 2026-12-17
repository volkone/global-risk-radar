"""Actual-clock, source identity, immutability and publication regression."""
import copy
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import premarket_capture as capture
import check_premarket_publication as publication
import taiwan_crash_watch as watch


def local(value):
    return dt.datetime.fromisoformat(value + "+08:00")


class QuoteSource:
    """Deterministic test-only payloads, never written to the real ledger."""
    def __init__(self, now, context, *, missing_session=False, bad_host=False, tw=None, wrong_symbol=False):
        self.now = now
        self.context = context
        self.requests = 0
        self.urls = []
        self.missing_session = missing_session
        self.bad_host = bad_host
        self.tw = tw or {}
        self.wrong_symbol = wrong_symbol

    def get(self, uri):
        self.requests += 1
        self.urls.append(uri)
        assert self.requests <= capture.MAX_REQUESTS
        if uri.startswith(watch.FMTQIK):
            month = parse_qs(urlparse(uri).query)["date"][0][:6]
            rows = [[str(int(d[:4])-1911)+"/"+d[5:7]+"/"+d[8:], str(v), "1000", "2000"]
                    for d,v in self.tw.items() if d[:7].replace("-","")==month]
            result = {"stat":"OK","fields":["日期","發行量加權股價指數","成交股數","成交金額"],"data":rows}
        else:
            if self.bad_host and "query2" in uri:
                raise OSError("test transient primary failure")
            symbol = "TSM" if "/TSM?" in uri else "^SOX"
            if self.wrong_symbol:
                symbol = "OTHER"
            required = self.context["us_date"]
            preceding = self.context["previous_us_date"]
            next_day = (dt.date.fromisoformat(required)+watch.ONE_DAY).isoformat()
            dates = [preceding, required, next_day]
            prices = [100, 97, 1]
            if self.missing_session:
                dates.pop(1)
                prices.pop(1)
            ticks = [dt.datetime.combine(dt.date.fromisoformat(d), watch.OPEN, watch.NEW_YORK).timestamp()
                     for d in dates]
            result = {"chart":{"result":[{
                "meta":{"symbol":symbol,"exchangeTimezoneName":"America/New_York"},
                "timestamp":ticks,"indicators":{"quote":[{"close":prices}]}
            }]}}
        raw = capture.canonical(result)
        return raw, {"source_url":uri, "response_sha256":capture.sha(raw),
                     "known_at_utc":self.now.astimezone(capture.UTC).isoformat()}


class PremarketTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.days = watch.calendar()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = local("2026-12-18T05:15:00")
        self.context = capture.target_context(self.now, self.days)
        self.tw = {d:100.0 for d in self.context["tw_dates"]}
        self.tw[self.context["tw_dates"][-1]] = 96.0
        capture.atomic(self.root/"docs/taiwan_premarket_capture_protocol.json",
                       {"first_expected_session":"2026-12-18"})
        capture.atomic(self.root/"storage/historical_taiex_close.json",{"records":[]})
        self.record_path = self.root/"storage/premarket/records/2026-12-18.json"
        self.save_snapshot()

    def save_snapshot(self, *, omit=(), at=None, provider="TWSE"):
        capture.atomic(self.root/"docs/data.json", {
            "updated_utc":(at or local("2026-12-17T22:00")).isoformat(),
            "metrics":{"taiex":{"provider":provider,"status":"ok",
                "official_history":[[d,v] for d,v in self.tw.items() if d not in omit]
                    + [["2026-12-18",5]],
                "official_sources":{"tw_price":{"provider":"TWSE",
                    "source_url":watch.FMTQIK+"?date=20261201"}}}}
        })

    def run_at(self, now=None, **kwargs):
        now = now or self.now
        source = QuoteSource(now,capture.target_context(now,self.days),**kwargs)
        report, created = capture.run(self.root,lambda:now,self.days,source)
        self.assertLessEqual(source.requests,capture.MAX_REQUESTS)
        return report,created,source

    def test_winter_window_and_required_us_session(self):
        for time,state in [("04:43","waiting_completed_sources"),("05:14:59","waiting_completed_sources"),
                           ("05:15","eligible"),("07:53","eligible"),("08:56:59","eligible"),
                           ("08:57","capture_deadline_passed")]:
            c = capture.target_context(local("2026-12-18T"+time),self.days)
            self.assertEqual((c["target_session"],c["us_date"],c["state"]),
                             ("2026-12-18","2026-12-17",state))

    def test_dst_weekend_and_holiday(self):
        summer = capture.target_context(local("2026-07-17T04:15"),self.days)
        self.assertEqual((summer["state"],summer["us_date"]),("eligible","2026-07-16"))
        summer_early = capture.target_context(local("2026-07-17T04:14:59"),self.days)
        self.assertEqual(summer_early["state"],"waiting_completed_sources")
        friday = capture.target_context(local("2026-12-18T21:00"),self.days)
        saturday = capture.target_context(local("2026-12-19T05:15"),self.days)
        self.assertEqual((friday["target_session"],friday["us_date"],friday["state"]),
                         ("2026-12-21","2026-12-18","waiting_completed_sources"))
        self.assertEqual((saturday["target_session"],saturday["state"]),("2026-12-21","eligible"))
        holiday = capture.target_context(local("2026-11-27T04:00"),self.days)
        self.assertEqual((holiday["us_date"],holiday["state"]),("2026-11-25","eligible"))

    def test_wait_before_US_close_uses_no_market_requests(self):
        report,created,source = self.run_at(local("2026-12-18T04:59"))
        self.assertFalse(created)
        self.assertEqual(report["state"],"waiting_completed_sources")
        self.assertEqual(source.requests,0)
        self.assertFalse(self.record_path.exists())
        self.assertEqual(report["required_us_session"],"2026-12-17")

    def test_capture_is_dated_immutable_and_not_recollected(self):
        report,created,source = self.run_at()
        self.assertTrue(created)
        self.assertEqual(source.requests,2)
        self.assertEqual(report["state"],"captured")
        r = report["latest"]
        self.assertEqual(r["date"],"2026-12-18")
        self.assertEqual(r["us_date"],"2026-12-17")
        self.assertEqual(r["taiwan"]["date"],"2026-12-17")
        self.assertEqual(r["taiwan"]["prior_day_pct"],-4)
        self.assertEqual(r["sox"]["value"],-3)
        self.assertEqual(r["tsm"]["value"],-3)
        self.assertEqual(r["status"],"alert")
        self.assertTrue(r["not_a_trading_instruction"])
        exact = self.record_path.read_bytes()
        report2,created2,source2 = self.run_at(local("2026-12-18T07:53"),missing_session=True)
        self.assertFalse(created2)
        self.assertEqual(source2.requests,0)
        self.assertEqual(self.record_path.read_bytes(),exact)
        self.assertEqual(report2["latest"],r)
        self.assertEqual(capture.latest_record(self.root,self.days,self.now),r)
        self.assertFalse(capture.atomic(self.record_path,{"forbidden":"overwrite"},once=True))
        self.assertEqual(self.record_path.read_bytes(),exact)

    def test_clear_requires_all_input_values(self):
        self.tw[self.context["tw_dates"][-1]]=99.0
        self.save_snapshot()
        report,created,_ = self.run_at()
        self.assertTrue(created)
        self.assertEqual(report["latest"]["status"],"clear")

    def test_missing_required_US_session_cannot_generate_clear(self):
        report,created,source = self.run_at(missing_session=True)
        self.assertFalse(created)
        self.assertEqual(report["state"],"capture_incomplete")
        self.assertEqual(source.requests,2)
        self.assertIsNone(report["latest"])
        self.assertFalse(self.record_path.exists())
        self.assertIn("expected_completed_US_sessions_missing",report["errors"][0])
        # A later eligible retry, not a retrospective fill.
        good,created2,_ = self.run_at(local("2026-12-18T06:31"))
        self.assertTrue(created2)
        self.assertEqual(good["state"],"captured")

    def test_wrong_instrument_is_unavailable(self):
        report,created,_ = self.run_at(wrong_symbol=True)
        self.assertFalse(created)
        self.assertEqual(report["state"],"capture_incomplete")
        self.assertIn("unexpected US instrument",report["errors"][0])

    def test_secondary_host_on_failure_with_budget(self):
        report,created,source = self.run_at(bad_host=True)
        self.assertTrue(created)
        self.assertEqual(source.requests,4)
        self.assertEqual(urlparse(report["latest"]["sox"]["source_url"]).hostname,
                         "query1.finance.yahoo.com")

    def test_missing_local_official_close_uses_exact_TWSE_month(self):
        last = self.context["tw_dates"][-1]
        self.save_snapshot(omit=[last])
        report,created,source = self.run_at(tw={last:96})
        self.assertTrue(created)
        self.assertEqual(source.requests,3)
        self.assertEqual(report["latest"]["taiwan_close_inputs"][-1]["kind"],"official_dated_response")
        self.assertEqual(report["latest"]["taiwan"]["prior_day_pct"],-4)

    def test_wrong_or_missing_TWSE_day_cannot_be_substituted(self):
        self.save_snapshot(omit=[self.context["tw_dates"][-1]])
        report,created,source = self.run_at(tw={"2026-12-18":1})
        self.assertFalse(created)
        self.assertEqual(report["state"],"capture_incomplete")
        self.assertEqual(source.requests,1)
        self.assertIn("missing_official_TWSE_closes",report["errors"][0])

    def test_future_or_nonofficial_snapshot_not_accepted(self):
        for opts in [{"at":local("2026-12-18T09:30")},{"provider":"Yahoo"}]:
            self.save_snapshot(**opts)
            report,created,_ = self.run_at()
            self.assertFalse(created)
            self.assertEqual(report["state"],"capture_incomplete")

    def test_cutoff_and_missing_session_cannot_backfill(self):
        report,created,source = self.run_at(local("2026-12-18T08:57"))
        self.assertFalse(created)
        self.assertEqual((report["state"],source.requests),("capture_deadline_passed",0))
        report,created,source = self.run_at(local("2026-12-18T09:00"))
        self.assertFalse(created)
        self.assertEqual(report["target_session"],"2026-12-21")
        self.assertIn("2026-12-18",report["missed_sessions_since_activation"])
        self.assertEqual(source.requests,0)
        self.assertFalse(self.record_path.exists())

    def test_capture_crossing_deadline_is_discarded(self):
        # The fetch begins legally but finishes after the safe cutoff.
        started = local("2026-12-18T08:56:59")
        completed = local("2026-12-18T08:57:01")
        calls = iter([started,completed])
        source = QuoteSource(started,capture.target_context(started,self.days))
        report,created = capture.run(self.root,lambda:next(calls,completed),self.days,source)
        self.assertFalse(created)
        self.assertEqual(report["state"],"capture_incomplete")
        self.assertIn("finished_after_safe_premarket_deadline",report["errors"][0])
        self.assertFalse(self.record_path.exists())

    def test_tampered_record_and_wrong_clock_rejected(self):
        r=self.run_at()[0]["latest"]
        for field,value in [("us_date","2026-12-16"),("captured_at","2026-12-18T09:00:00+08:00"),
                            ("status","clear"),("taiwan_inputs_sha256","0"*64)]:
            bad=copy.deepcopy(r)
            bad[field]=value
            with self.assertRaises(ValueError):
                capture.verify_record(bad,self.days,local("2026-12-18T10:00"))
        bad=copy.deepcopy(r)
        bad["sox"]["response_sha256"]="z"*64
        with self.assertRaises(ValueError):
            capture.verify_record(bad,self.days,self.now)

    def test_publication_recovery_uses_no_extra_market_requests(self):
        report=self.run_at()[0]
        def fail():
            raise OSError("publication inaccessible")
        self.assertTrue(publication.needed(report,False,self.now,lambda:{}))
        self.assertTrue(publication.needed(report,False,self.now,fail))
        self.assertFalse(publication.needed(report,False,self.now,lambda:report))
        self.assertFalse(publication.needed(report,False,local("2026-12-18T09:00"),fail))
        self.assertTrue(publication.needed(report,True,self.now,lambda:report))
        waiting=dict(report,target_session="2026-12-21")
        self.assertFalse(publication.needed(waiting,False,self.now,fail))

    def test_regular_collector_preserves_record_without_market_repoll(self):
        r=self.run_at()[0]["latest"]
        calls=[]
        def fail(uri):
            calls.append(uri)
            raise OSError("test")
        v=watch.snapshot({"inst":{},"margin":{}},{},self.tw,fail,self.now,self.days,
                         utcnow=lambda:self.now,premarket_record=r)
        self.assertEqual(v["premarket"],r)
        self.assertFalse(any("finance.yahoo.com" in u for u in calls))


if __name__ == "__main__":
    unittest.main()
