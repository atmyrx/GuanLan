"""Do not confuse missing quotes with exchange closure."""
import unittest
from pathlib import Path
from datetime import date
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class SettlementCalendar(unittest.TestCase):
    def namespace(self):
        ns = {"date": date}
        functions_from(BASE / "settle_results.py", ["close_map"], ns)
        return ns

    def test_open_day_missing_prices_does_not_use_previous_day(self):
        ns = self.namespace()
        ns["local_close"] = lambda d: (
            {"600000": 10} if d == "20261015" else None)

        def api(name, params, fields):
            if name == "trade_cal":
                return {"fields": ["cal_date", "is_open"],
                        "items": [["20261016", 1], ["20261015", 1]]}
            return {"fields": ["ts_code", "close"], "items": []}

        ns["api_close"] = lambda api, d: {}
        prices, source, used = ns["close_map"](api, "2026-10-16")
        self.assertIsNone(prices)
        self.assertIsNone(used)

    def test_calendar_failure_does_not_guess_weekend(self):
        ns = self.namespace()
        ns["local_close"] = lambda d: (
            {"600000": 10} if d == "20261016" else None)
        ns["api_close"] = lambda api, d: {}
        prices, source, used = ns["close_map"](
            lambda *args: None, "2026-10-17")
        self.assertIsNone(prices)
        self.assertIsNone(used)
        self.assertEqual(source, "calendar_unavailable")

    def test_calendar_gap_does_not_skip_unknown_day(self):
        ns = self.namespace()
        ns["local_close"] = lambda d: (
            {"600000": 10} if d == "20261015" else None)
        ns["api_close"] = lambda api, d: {}
        calendar = {"fields": ["cal_date", "is_open"],
                    "items": [["20261017", 0], ["20261015", 1]]}
        prices, source, used = ns["close_map"](
            lambda *args: calendar, "2026-10-17")
        self.assertIsNone(prices)
        self.assertIsNone(used)
        self.assertEqual(source, "calendar_incomplete")

    def test_nearest_open_day_missing_does_not_roll_further(self):
        ns = self.namespace()
        ns["local_close"] = lambda d: (
            {"600000": 10} if d == "20261015" else None)
        ns["api_close"] = lambda api, d: {}
        calendar = {"fields": ["cal_date", "is_open"],
                    "items": [["20261017", 0], ["20261016", 1],
                              ["20261015", 1]]}
        prices, source, used = ns["close_map"](
            lambda *args: calendar, "2026-10-17")
        self.assertIsNone(prices)
        self.assertIsNone(used)

    def test_confirmed_closed_day_uses_nearest_open_day(self):
        ns = self.namespace()
        ns["local_close"] = lambda d: (
            {"600000": 10} if d == "20261016" else None)

        def api(name, params, fields):
            if name == "trade_cal":
                return {"fields": ["cal_date", "is_open"],
                        "items": [["20261017", 0], ["20261016", 1]]}
            return {"fields": ["ts_code", "close"], "items": []}

        ns["api_close"] = lambda api, d: {}
        prices, source, used = ns["close_map"](api, "2026-10-17")
        self.assertEqual(prices, {"600000": 10})
        self.assertEqual(used, "2026-10-16")


if __name__ == "__main__":
    unittest.main()