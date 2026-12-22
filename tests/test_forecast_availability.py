"""Forecast availability contracts; synthetic upstream tables only."""
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import pandas as pd
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class ForecastAvailabilityTests(unittest.TestCase):
    def run_rows(self, rows):
        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 10, 19, 19, 0, tzinfo=tz)
        frame = pd.DataFrame(rows)
        calls = []
        def upstream(**kwargs):
            calls.append(kwargs)
            return frame
        ns = {
            "datetime": FixedDatetime, "timedelta": timedelta, "pd": pd,
            "ak": SimpleNamespace(stock_yjyg_em=upstream),
            "safe_request": lambda fn, **kwargs: fn(**kwargs),
            "log": lambda *args: None}
        functions_from(BASE / "gl_datahub.py", ["_ak_earnings_forecast"], ns)
        result, period = ns["_ak_earnings_forecast"]("20260930")
        self.assertEqual(period, "20260930")
        self.assertEqual(calls, [{"date": "20260930"}])
        return result

    def test_future_and_invalid_announcements_excluded(self):
        rows = self.run_rows([
            {"公告日期": "2026-10-19", "股票代码": "600000"},
            {"公告日期": "2026-10-20", "股票代码": "600001"},
            {"公告日期": "invalid", "股票代码": "600002"}])
        self.assertEqual([r["股票代码"] for r in rows], ["600000"])

    def test_absent_price_column_is_not_suspension(self):
        rows = self.run_rows([
            {"公告日期": "20261018", "股票代码": "600000"}])
        self.assertEqual(len(rows), 1)
        self.assertNotIn("停牌标记", rows[0])
        self.assertNotIn("报价状态", rows[0])

    def test_missing_price_only_reports_unknown(self):
        rows = self.run_rows([
            {"公告日期": "2026-10-18", "股票代码": "600000",
             "最新价": float("nan")}])
        self.assertIsNone(rows[0]["最新价"])
        self.assertEqual(rows[0]["报价状态"], "缺失；停牌状态未知")
        self.assertNotIn("停牌标记", rows[0])

class ForecastDefaultPeriodTests(unittest.TestCase):
    def evaluate(self, instant):
        from datetime import timezone
        calls = []
        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
        def upstream(**kwargs):
            calls.append(kwargs)
            return pd.DataFrame()
        ns = {
            "datetime": FixedDatetime, "timedelta": timedelta, "pd": pd,
            "ak": SimpleNamespace(stock_yjyg_em=upstream),
            "safe_request": lambda fn, **kwargs: fn(**kwargs),
            "log": lambda *args: None}
        functions_from(BASE / "gl_datahub.py", ["_ak_earnings_forecast"], ns)
        records, period = ns["_ak_earnings_forecast"]()
        self.assertEqual(records, [])
        self.assertEqual(calls, [{"date": period}])
        return period

    def test_default_period_for_every_month(self):
        from datetime import timezone
        china = timezone(timedelta(hours=8))
        for month in range(1, 13):
            expected = (
                "20251231" if month <= 3 else
                "20260331" if month <= 6 else
                "20260630" if month <= 9 else "20260930")
            with self.subTest(month=month):
                instant = datetime(2026, month, 15, 12, tzinfo=china)
                self.assertEqual(self.evaluate(instant), expected)

    def test_china_timezone_quarter_boundary(self):
        from datetime import timezone
        before = datetime(2026, 9, 30, 15, 59, tzinfo=timezone.utc)
        after = datetime(2026, 9, 30, 16, 0, tzinfo=timezone.utc)
        self.assertEqual(self.evaluate(before), "20260630")
        self.assertEqual(self.evaluate(after), "20260930")


if __name__ == "__main__":
    unittest.main()