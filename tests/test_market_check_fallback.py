"""Isolated regression tests for gl_screening.market_check() AKShare fallback."""
import sys
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_screening  # noqa: E402


class _FakeSeries:
    def __init__(self, values):
        self._values = list(values)

    def tail(self, n):
        return _FakeSeries(self._values[-n:])

    def tolist(self):
        return list(self._values)


class _FakeDF:
    def __init__(self, closes):
        self._closes = list(closes)

    def __len__(self):
        return len(self._closes)

    def __getitem__(self, key):
        if key != "close":
            raise KeyError(key)
        return _FakeSeries(self._closes)


class MarketCheckFallbackTests(unittest.TestCase):
    def test_tushare_primary_path_works(self):
        # 60 descending days (newest first, as Tushare returns): monotonic uptrend
        items = [
            ["000300.SH", f"202612{i:02d}", 3900.0 + (60 - i) * 2.0, 0.50]
            for i in range(60)
        ]
        ts_payload = {"fields": ["ts_code", "trade_date", "close", "pct_chg"], "items": items}
        with mock.patch.object(gl_screening, "_tushare_api", return_value=ts_payload):
            res = gl_screening.market_check()
        self.assertNotIn("error", res)
        self.assertEqual(res["index"], "沪深300")
        self.assertEqual(res["trend"], "多头排列")
        self.assertEqual(res["risk_factor"], 1.0)
        self.assertEqual(res["pct_chg"], 0.5)

    def test_akshare_fallback_survives_when_tushare_returns_none(self):
        # 65 ascending closes (oldest first, as AKShare returns): monotonic uptrend
        closes = [3800.0 + i * 2.0 for i in range(65)]
        fake_df = _FakeDF(closes)
        with (
            mock.patch.object(gl_screening, "_tushare_api", return_value=None),
            mock.patch.object(gl_screening, "safe_request", return_value=fake_df),
        ):
            res = gl_screening.market_check()
        self.assertNotIn("error", res, f"Unexpected fallback error: {res}")
        self.assertEqual(res["index"], "沪深300")
        self.assertEqual(res["close"], round(closes[-1], 2))
        expected_pct = round((closes[-1] - closes[-2]) / closes[-2] * 100, 2)
        self.assertEqual(res["pct_chg"], expected_pct)
        self.assertEqual(res["trend"], "多头排列")
        self.assertEqual(res["risk_factor"], 1.0)

    def test_both_sources_unavailable_returns_explicit_error(self):
        with (
            mock.patch.object(gl_screening, "_tushare_api", return_value=None),
            mock.patch.object(gl_screening, "safe_request", return_value=None),
        ):
            res = gl_screening.market_check()
        self.assertIn("error", res)


if __name__ == "__main__":
    unittest.main()
