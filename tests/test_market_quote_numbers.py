"""Market-rule numeric contracts; synthetic quotes, no network or booking."""
import math
import unittest
from pathlib import Path
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class MarketQuoteNumberTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timedelta, timezone
        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = datetime(2026, 10, 19, 10, 0,
                                   tzinfo=timezone(timedelta(hours=8)))
                return instant.astimezone(tz) if tz is not None else instant.replace(tzinfo=None)
        self.ns = {"math": math, "_limit_band": lambda *a: .1,
                   "datetime": FixedDatetime, "timedelta": timedelta}
        self.host = {"_tushare_api": lambda *a, **k: {
            "fields": ["cal_date", "is_open"], "items": [["20261019", 1]]}}
        functions_from(BASE / "paper_trading.py", ["_check_market_rules"], self.ns)
        self.quote = {
            "名称": "TEST", "最新价": 10, "今开": 10,
            "最高": 10.2, "最低": 9.8, "昨收": 10, "成交量": 1000,
            "时间戳": "2026-10-19 10:00:00",
        }

    def test_invalid_numeric_fields_are_explicitly_rejected(self):
        for field in ("最新价", "今开", "最高", "最低", "昨收", "成交量"):
            for value in (float("nan"), float("inf"), -1, True, "invalid"):
                with self.subTest(field=field, value=repr(value)):
                    quote = dict(self.quote)
                    quote[field] = value
                    result = self.ns["_check_market_rules"](
                        "600000", quote, "buy", host=self.host)
                    self.assertIsInstance(result, dict)
                    self.assertEqual(result.get("status"), "rejected", result)
                    self.assertEqual(result.get("reason"), "invalid_quote_numeric", result)

    def test_valid_quote_preserves_market_rule_success(self):
        self.assertIsNone(self.ns["_check_market_rules"](
            "600000", self.quote, "buy", host=self.host))

if __name__ == "__main__":
    unittest.main()