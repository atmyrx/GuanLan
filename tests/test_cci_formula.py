"""CCI regression with synthetic OHLC; no network or ledger writes."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
import pandas as pd
import main as gl


class CCIFormulaTests(unittest.TestCase):
    def calculate(self, values):
        close = np.asarray(values, dtype=float)
        frame = pd.DataFrame({
            "date": pd.date_range("2026-01-01", periods=len(close)).astype(str),
            "close": close, "high": close + 1, "low": close - 1,
            "volume": np.full(len(close), 1000)})
        unavailable = lambda *args, **kwargs: None
        indicators = SimpleNamespace(
            stoch=unavailable, obv=unavailable,
            atr=unavailable, willr=unavailable)
        with patch.object(gl, "_sina_kline", return_value=frame), \
                patch.object(gl, "_PTA_AVAILABLE", True), \
                patch.object(gl, "ta", indicators, create=True):
            result = gl.get_kline_with_indicators("600000", days=len(close))
        self.assertNotIn("error", result, result)
        return result["latest"]["CCI"]

    def test_standard_formula_matches_independent_window(self):
        values = [20 + i * .13 + (i % 5) * .17 for i in range(80)]
        window = values[-14:]
        mean = sum(window) / 14
        deviation = sum(abs(value - mean) for value in window) / 14
        expected = round((window[-1] - mean) / (.015 * deviation), 2)
        self.assertAlmostEqual(self.calculate(values), expected, places=2)

    def test_constant_window_is_unknown_not_zero(self):
        self.assertIsNone(self.calculate([20] * 80))

    def test_short_window_is_unknown(self):
        self.assertIsNone(self.calculate([20 + i * .1 for i in range(10)]))


if __name__ == "__main__":
    unittest.main()