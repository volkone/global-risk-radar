"""The official futures position must not fall behind the latest due session."""
import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect
import taiwan_crash_watch as watch


class LatestTAIFEXSessionTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 13, 21, 0, tzinfo=watch.TAIPEI).astimezone(dt.timezone.utc)
        self.latest = "2026-12-11"
        self.latest_record = {
            "status": "ok", "date": self.latest, "provider": "TAIFEX", "unit": "口",
            "foreign_tx_net_oi": -96653, "contract": "臺股期貨",
            "trader": "外資及陸資", "source_url": "https://www.taifex.com.tw/cht/3/futContractsDateExcel",
        }

    def old(self, record, *, expired=False):
        stamp = self.now.isoformat()
        return {
            "source_checks": {"tw_margin": stamp, "tw_cash_inst": stamp,
                              "tw_futures": (self.now-dt.timedelta(days=2)).isoformat() if expired else stamp},
            "metrics": {
                "margin": {"official_sources": {"margin": {
                    "status": "ok", "date": self.latest, "unit": "TWD", "value": 423824097000,
                    "source_url": collect.TW_ENDPOINTS["margin"]
                }}},
                "inst": {"official_sources": {
                    "cash_inst": {"status": "ok", "date": self.latest, "categories": []},
                    "futures": record,
                }}
            }
        }

    def metrics(self):
        return {"margin": {"status": "unavailable"}, "inst": {"status": "unavailable"}}

    def test_latest_due_session_uses_trading_day_and_cutoff(self):
        self.assertEqual(collect.expected_taifex_session(self.now), self.latest)
        monday = dt.datetime(2026, 12, 14, 19, 59, tzinfo=watch.TAIPEI)
        self.assertEqual(collect.expected_taifex_session(monday), self.latest)
        self.assertEqual(collect.expected_taifex_session(monday.replace(hour=20)), "2026-12-14")

    def test_weekend_old_cached_record_fetches_friday(self):
        stale = dict(self.latest_record, date="2026-12-10", foreign_tx_net_oi=-100001)
        metrics = self.metrics()
        with patch.object(collect, "NOW", self.now), patch.object(
                collect, "official_daily_taiwan", return_value=self.latest_record) as fetch:
            collect.taiwan(metrics, self.old(stale))
            fetch.assert_called_once_with(self.latest)
        self.assertEqual(metrics["inst"]["futures_date"], self.latest)
        self.assertEqual(metrics["inst"]["foreign_tx_net_oi"], -96653)

    def test_fresh_verified_record_does_not_fetch_again(self):
        metrics = self.metrics()
        with patch.object(collect, "NOW", self.now), patch.object(
                collect, "official_daily_taiwan") as fetch:
            collect.taiwan(metrics, self.old(self.latest_record))
            fetch.assert_not_called()
        self.assertEqual(metrics["inst"]["futures_date"], self.latest)

    def test_expired_cache_is_not_replaced_by_older_open_api(self):
        metrics = self.metrics()
        openapi = [{"Date": "20261210", "ContractCode": "TX",
                    "Item": "外資", "OpenInterest(Net)": "-100001"}]
        with patch.object(collect, "NOW", self.now), patch.object(
                collect, "official_rows", return_value=openapi), patch.object(
                collect, "official_daily_taiwan") as fetch:
            collect.taiwan(metrics, self.old(self.latest_record, expired=True))
            fetch.assert_not_called()
        self.assertEqual(metrics["inst"]["foreign_tx_net_oi"], -96653)
        self.assertEqual(metrics["inst"]["futures_date"], self.latest)

    def test_failed_dated_fetch_marks_older_record_stale(self):
        metrics = self.metrics()
        prior = dict(self.latest_record, date="2026-12-10")
        with patch.object(collect, "NOW", self.now), patch.object(
                collect, "official_daily_taiwan", side_effect=OSError("unavailable")):
            collect.taiwan(metrics, self.old(prior))
        record = metrics["inst"]["official_sources"]["futures"]
        self.assertEqual(record["date"], "2026-12-10")
        self.assertEqual(record["cache_status"], "stale")
        self.assertIn("expected_TAIFEX_session_missing", record["last_error"])


if __name__ == "__main__":
    unittest.main()
