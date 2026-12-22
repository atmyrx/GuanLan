"""Completed-session temperature contracts; synthetic data only."""
import copy
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import pandas as pd
import main as gl
from temperature_data import load_inputs

class TemperatureTurnoverTests(unittest.TestCase):
    def fixture(self):
        self.now = datetime(2026, 10, 19, 22, tzinfo=timezone(timedelta(hours=8)))
        self.data = {
            "daily": {"fields": ["ts_code", "trade_date", "pct_chg", "amount"],
                      "items": [["600000.SH", "20261019", 1, 100000],
                                ["000001.SZ", "20261019", -1, 200000]]},
            "daily_basic": {"fields": ["ts_code", "trade_date", "turnover_rate"],
                            "items": [["000001.SZ", "20261019", 2],
                                      ["600000.SH", "20261019", 0]]}}
        def api(name, params, fields):
            if name == "trade_cal":
                end = datetime.strptime(params["end_date"], "%Y%m%d").date()
                start = datetime.strptime(params["start_date"], "%Y%m%d").date()
                rows = []
                while start <= end:
                    rows.append([start.strftime("%Y%m%d"),
                                 int(start.weekday() < 5)])
                    start += timedelta(days=1)
                return {"fields": ["cal_date", "is_open"], "items": rows}
            return copy.deepcopy(self.data[name])
        return api

    def evaluate(self, api, up=None, down=None):
        return load_inputs(
            api, lambda **kw: pd.DataFrame({"代码": ["600000"]}) if up is None else up,
            lambda **kw: pd.DataFrame({"代码": ["000001"]}) if down is None else down,
            now=self.now)

    def test_aligned_inputs_and_amount_units(self):
        result = self.evaluate(self.fixture())
        self.assertEqual(result["sample_count"], 2)
        self.assertEqual(result["turnover_median"], 1)
        self.assertEqual(result["total_amount_yi"], 3)
        self.assertEqual(result["date"], "20261019")
        self.assertEqual(result["advance"], 1)
        self.assertEqual(result["decline"], 1)

    def test_missing_duplicate_future_and_invalid_numbers_rejected(self):
        mutations = [
            lambda: self.data["daily_basic"]["items"].pop(),
            lambda: self.data["daily"]["items"].append(
                list(self.data["daily"]["items"][0])),
            lambda: self.data["daily"]["items"][0].__setitem__(1, "20261020"),
            lambda: self.data["daily_basic"]["items"][0].__setitem__(2, None),
            lambda: self.data["daily_basic"]["items"][0].__setitem__(2, float("inf")),
            lambda: self.data["daily"]["items"][0].__setitem__(3, -1)]
        for mutate in mutations:
            api = self.fixture()
            mutate()
            with self.assertRaises(ValueError):
                self.evaluate(api)

    def test_limit_pool_missing_or_outside_universe_rejected(self):
        for frame in (pd.DataFrame(), pd.DataFrame({"代码": ["999999"]}),
                      pd.DataFrame({"代码": ["600000", "600000"]})):
            api = self.fixture()
            with self.assertRaises(ValueError):
                self.evaluate(api, up=frame)

    def test_intraday_uses_previous_completed_session(self):
        api = self.fixture()
        self.now = self.now.replace(hour=10)
        for data in self.data.values():
            for row in data["items"]:
                row[1] = "20261016"
        self.assertEqual(self.evaluate(api)["date"], "20261016")

    def test_after_close_does_not_accept_previous_session_rows(self):
        api = self.fixture()
        for data in self.data.values():
            for row in data["items"]:
                row[1] = "20261016"
        with self.assertRaises(ValueError):
            self.evaluate(api)

    def test_missing_calendar_day_rejected(self):
        original = self.fixture()
        def api(name, params, fields):
            result = original(name, params, fields)
            if name == "trade_cal":
                result["items"] = result["items"][:-1]
            return result
        with self.assertRaises(ValueError):
            self.evaluate(api)

    def test_score_formula_preserved_and_failure_unknown(self):
        inputs = self.evaluate(self.fixture())
        with patch("temperature_data.load_inputs", return_value=inputs):
            result = gl.market_temperature()
        expected = round(50 + (1 - 1) * 20 + (1 - 1) * .3
                         + (3 - 8000) / 500 + (1 - 2.5) / .5, 1)
        self.assertEqual(result["score"], expected)
        self.assertEqual(result["mode"], "completed_session")
        with patch("temperature_data.load_inputs",
                   side_effect=ValueError("PRIVATE_MARKER")):
            result = gl.market_temperature()
        self.assertIsNone(result["score"])
        self.assertIsNone(result["sentiment"])
        self.assertNotIn("PRIVATE_MARKER", str(result))

if __name__ == "__main__":
    unittest.main()