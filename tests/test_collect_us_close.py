import datetime as dt
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect
import taiwan_crash_watch as watch


class CompletedUSCloseTests(unittest.TestCase):
    def test_open_session_candle_enters_daily_history_only_after_cutoff(self):
        nov_open = dt.datetime(2026, 11, 30, 9, 30, tzinfo=watch.NEW_YORK)
        dec_open = dt.datetime(2026, 12, 1, 9, 30, tzinfo=watch.NEW_YORK)
        mid_session = dec_open.replace(hour=11, minute=52)
        after_close = dec_open.replace(hour=16, minute=15)
        response = {"chart": {"result": [{
            "meta": {"symbol": "^NDX", "exchangeTimezoneName": "America/New_York"},
            "timestamp": [int(nov_open.timestamp()), int(dec_open.timestamp())],
            "indicators": {"quote": [{"close": [27065.43, 27000.0]}]},
        }]}}
        with patch.object(collect, "fetch", return_value=json.dumps(response)):
            self.assertEqual(
                collect.yahoo("%5ENDX", completed_through=watch.expected_us_session(mid_session)),
                [("2026-11-30", 27065.43)],
            )
            self.assertEqual(
                collect.yahoo("%5ENDX", completed_through=watch.expected_us_session(after_close)),
                [("2026-11-30", 27065.43), ("2026-12-01", 27000.0)],
            )


if __name__ == "__main__":
    unittest.main()
