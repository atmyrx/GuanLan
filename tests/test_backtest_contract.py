"""Hand-calculated research backtest contracts. No quotes, trades or ledger IO."""
import math
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class BacktestContract(unittest.TestCase):
    def setUp(self):
        self.ns = {"pd": pd, "np": np, "_ts_code": lambda s: s + ".SH",
                   "_calc_fees": lambda symbol, price, qty, side: {"total_fee": 5}}
        functions_from(BASE / "gl_backtest.py", ["_get_kline_range", "_gen_signals",
                       "_run_backtest_core", "_calc_metrics", "backtest"], self.ns)

    def simulate(self, bars, capital=10000):
        frame = pd.DataFrame(bars, columns=["date","open","close","volume","signal"])
        trades, curve, final = self.ns["_run_backtest_core"](frame, capital, symbol="600000")
        return trades, final, self.ns["_calc_metrics"](curve, trades, capital, "fixture")

    def test_first_close_signal_cannot_collect_overnight_gap(self):
        trades, final, metrics = self.simulate([
            ("2026-11-16", 10, 10, 1000, 1), ("2026-11-17", 12, 12, 1000, 0)])
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t["signal_date"], t["date"], t["price"], t["shares"]),
                         ("2026-11-16", "2026-11-17", 12, 800))
        self.assertEqual(final, 9995)
        self.assertIsNone(metrics["win_rate"])

    def test_last_signal_zero_volume_and_insufficient_cash(self):
        for signals, volume, capital in [((0, 1), 1000, 2000),
                                         ((1, 0), 0, 2000),
                                         ((1, 0), 1000, 1004.99)]:
            with self.subTest(signals=signals, volume=volume, capital=capital):
                trades, final, metrics = self.simulate([
                    ("2026-11-16", 10, 10, 1000, signals[0]),
                    ("2026-11-17", 10, 10, volume, signals[1])], capital)
                self.assertEqual(trades, [])
                self.assertEqual(final, capital)
                self.assertIsNone(metrics["sharpe_ratio"])

    def test_gross_gain_is_net_loss_after_fees(self):
        trades, final, metrics = self.simulate([
            ("2026-11-16", 10, 10, 1000, 1),
            ("2026-11-17", 10, 10, 1000, -1),
            ("2026-11-18", 10.01, 10.01, 1000, 0)], 1005)
        self.assertEqual([t["shares"] for t in trades], [100, 100])
        self.assertEqual(trades[0]["cash_debit"], 1005)
        self.assertEqual(trades[1]["cash_credit"], 996)
        self.assertEqual((trades[1]["pnl"], final, metrics["total_pnl"],
                          metrics["win_rate"]), (-9, 996, -9, 0))

    def test_sharpe_uses_daily_excess_and_sample_volatility(self):
        metrics = self.ns["_calc_metrics"]([{"equity": e} for e in
                    (100, 101, 98.98)], [], 100, "fixture")
        # Two daily returns: +1% and -2%.
        rf = 1.02**(1/252) - 1
        expected = math.sqrt(252) * (-.005 - rf) / (.03 / math.sqrt(2))
        self.assertEqual(metrics["sharpe_ratio"], round(expected, 2))
        flat = self.ns["_calc_metrics"]([{"equity":100}]*3, [], 100, "fixture")
        self.assertIsNone(flat["sharpe_ratio"])

    def provider(self, factor_rows):
        days = ["20261117","20261116"]
        def api(name, params, fields):
            keys = fields.split(",")
            if name == "daily":
                rows = [dict(ts_code="600000.SH", trade_date=d, open=10, high=11,
                             low=9, close=10.5, vol=1000) for d in days]
            else:
                self.assertEqual(name, "adj_factor")
                rows = [dict(ts_code="600000.SH", trade_date=d, adj_factor=f)
                        for d, f in factor_rows]
            return {"fields":keys, "items":[[r[k] for k in keys] for r in rows]}
        self.ns["_tushare_api"] = api

    def test_signal_price_is_not_execution_price(self):
        self.provider([("20261116",2),("20261117",2)])
        df = self.ns["_get_kline_range"]("600000","20261116","20261117")
        self.assertEqual(df["date"].tolist(), ["2026-11-16","2026-11-17"])
        self.assertEqual(df["signal_close"].tolist(), [21,21])
        self.assertEqual(df["open"].tolist(), [10,10])

    def test_missing_changed_or_duplicate_factor_refuses_return(self):
        for rows in ([("20261116",1)], [("20261116",1),("20261117",2)],
                     [("20261116",1),("20261116",1)]):
            with self.subTest(rows=rows):
                self.provider(rows)
                result = self.ns["backtest"]("600000","20261116","20261117")
                self.assertEqual(result["status"], "unavailable")
                self.assertNotIn("metrics", result)