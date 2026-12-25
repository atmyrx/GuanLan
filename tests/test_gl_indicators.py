# -*- coding: utf-8 -*-
"""Regression tests for pure-Python technical indicators fallback (PR #767 + OBV exact fix)."""
import math
import unittest

import gl_indicators as gi

try:
    import numpy as np
    import pandas as pd
    import pandas_ta as ta
    _HAS_PTA = True
except Exception:
    _HAS_PTA = False


class TestGlIndicators(unittest.TestCase):
    def _sample_ohlcv(self, n=80):
        highs, lows, closes, vols = [], [], [], []
        price = 20.0
        for i in range(n):
            drift = math.sin(i * 0.25) * 0.6 + (0.04 if i % 5 != 0 else -0.35)
            c = round(max(2.0, price + drift), 2)
            h = round(max(price, c) + 0.35 + (i % 3) * 0.1, 2)
            l = round(min(price, c) - 0.30 - (i % 4) * 0.08, 2)
            v = float(10000 + (i % 7) * 1500)
            highs.append(h)
            lows.append(l)
            closes.append(c)
            vols.append(v)
            price = c
        return highs, lows, closes, vols

    @unittest.skipUnless(_HAS_PTA, "pandas_ta not installed")
    def test_exact_equivalence_with_pandas_ta(self):
        h, l, c, v = self._sample_ohlcv(90)
        df = pd.DataFrame({"high": h, "low": l, "close": c, "volume": v}, dtype="float64")

        atr_py = gi.calc_atr_series_wilder(h, l, c, period=14)
        atr_ta = ta.atr(df["high"], df["low"], df["close"], length=14)
        self.assertAlmostEqual(round(atr_py[-1], 2), round(float(atr_ta.iloc[-1]), 2), places=2)

        k_py, d_py, j_py = gi.calc_kdj_series(h, l, c, k_period=9, d_period=3, smooth_k=3)
        st = ta.stoch(df["high"], df["low"], df["close"], k=9, d=3, smooth_k=3)
        k_ta = round(float(st.iloc[-1, 0]), 2)
        d_ta = round(float(st.iloc[-1, 1]), 2)
        j_ta = round(3.0 * k_ta - 2.0 * d_ta, 2)
        self.assertEqual(k_py[-1], k_ta)
        self.assertEqual(d_py[-1], d_ta)
        self.assertEqual(j_py[-1], j_ta)

        obv_py = gi.calc_obv_series(c, v)
        obv_ta = ta.obv(df["close"], df["volume"])
        self.assertEqual(obv_py[-1], round(float(obv_ta.iloc[-1]), 0))
        self.assertEqual(obv_py[0], 0.0)

        wr_py = gi.calc_willr_series(h, l, c, length=14)
        wr_ta = ta.willr(df["high"], df["low"], df["close"], length=14)
        self.assertEqual(wr_py[-1], round(float(wr_ta.iloc[-1]), 2))

        cci_py = gi.calc_cci_series(h, l, c, length=14)
        tp = (df["high"] + df["low"] + df["close"]) / 3.0
        tp_sma = tp.rolling(14).mean()
        md = tp.rolling(14).apply(lambda s: np.abs(s - s.mean()).mean(), raw=True)
        cci_ta = ((tp - tp_sma) / (0.015 * md)).iloc[-1]
        self.assertEqual(cci_py[-1], round(float(cci_ta), 2))

    def test_limit_locked_flat_bars_and_bad_inputs(self):
        h = [10.0] * 25
        l = [10.0] * 25
        c = [10.0] * 25
        v = [5000.0] * 25
        k, d, j = gi.calc_kdj_series(h, l, c)
        self.assertEqual(k[-1], 50.0)
        self.assertEqual(d[-1], 50.0)
        self.assertEqual(j[-1], 50.0)
        wr = gi.calc_willr_series(h, l, c)
        self.assertEqual(wr[-1], -50.0)
        cci = gi.calc_cci_series(h, l, c)
        self.assertIsNone(cci[-1])
        obv = gi.calc_obv_series(c, v)
        self.assertEqual(obv[-1], 0.0)

        bad_c = [None, True, float("nan"), float("inf"), -1.0, 10.0, 11.0, 10.5]
        bad_v = [100, False, float("nan"), 100, -5, 200, 300, 150]
        res = gi.calc_obv_series(bad_c, bad_v)
        self.assertEqual(len(res), len(bad_c))
        self.assertEqual(res[5], 0.0)
        self.assertEqual(res[6], 300.0)
        self.assertEqual(res[7], 150.0)


if __name__ == "__main__":
    unittest.main()
