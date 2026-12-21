"""Post-close collection is exchange-date aware, bounded and fail closed."""
from datetime import date, datetime, timedelta
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import taiwan_freshness as f
from quality import evaluate

class PostcloseTests(unittest.TestCase):
    def setUp(self):
        self.calendar = {date(2026, 12, 18)+timedelta(days=i): i not in (1,2,5)
                         for i in range(8)}
        self.old = {"status":"ok","date":"2026-12-18"}
        self.metrics = {"margin":{"official_sources":{"margin":self.old}},
                        "maint":self.old,
                        "inst":{"official_sources":{"cash_inst":self.old,"futures":self.old}}}
    def now(self, hour=21, minute=30, day=21):
        return datetime(2026,12,day,hour,minute,tzinfo=f.TAIPEI)
    def test_after_cutoff_all_four_dates_due(self):
        self.assertEqual(set(f.expected_dates(self.now(),self.calendar).values()), {"2026-12-21"})
    def test_holiday_and_weekend_use_last_session(self):
        self.assertEqual(set(f.expected_dates(self.now(day=20),self.calendar).values()),{"2026-12-18"})
        self.assertEqual(set(f.expected_dates(self.now(day=23),self.calendar).values()),{"2026-12-22"})
    def test_before_cutoff_retains_previous_date(self):
        self.assertEqual(set(f.expected_dates(self.now(16,59),self.calendar).values()),{"2026-12-18"})
        self.assertEqual(f.expected_dates(self.now(17,0),self.calendar)["cash_inst"],"2026-12-21")
    def test_night_reservation_only_two_attempts_and_missing_only(self):
        _,first,ledger=f.plan(self.metrics,{},self.now(),self.calendar)
        self.assertEqual(set(first),set(f.CUTOFFS))
        _,early,ledger=f.plan(self.metrics,ledger,self.now(21,40),self.calendar)
        self.assertEqual(early,[])
        self.metrics["maint"]={"date":"2026-12-21","status":"ok"}
        _,second,ledger=f.plan(self.metrics,ledger,self.now(21,50),self.calendar)
        self.assertEqual(set(second),{"cash_inst","futures","margin"})
        _,third,ledger=f.plan(self.metrics,ledger,self.now(23,0),self.calendar)
        self.assertEqual(third,[])
        self.assertEqual(f.report(self.metrics,ledger,self.now(23,0),self.calendar)["retry_remaining"],0)
    def test_current_dates_do_not_need_new_requests(self):
        _,allowed,ledger=f.plan(self.metrics,{},self.now(day=20),self.calendar)
        self.assertEqual(allowed,[])
        self.assertTrue(f.report(self.metrics,ledger,self.now(day=20),self.calendar)["complete"])
    def test_quality_blocks_previous_session_despite_small_calendar_age(self):
        result=evaluate({"metrics":self.metrics},{}, now=self.now(),calendar=self.calendar)
        for k in ("margin","maint","inst.cash_inst","inst.futures"):
            self.assertEqual(result["metrics"][k]["quality"],"blocked")
            self.assertIn("expected_trading_session_missing",result["metrics"][k]["errors"])
    def test_unknown_calendar_fails_closed(self):
        report=f.report(self.metrics,{"attempts":[]},self.now(),{})
        self.assertFalse(report["complete"])
        self.assertEqual(report["sources"]["maint"]["status"],"calendar_unverified")

if __name__=="__main__":
    unittest.main()
