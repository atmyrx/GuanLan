"""v3.0 Batch-2 regressions: unified Wilder RSI, R01.5 precision, and reduced over-defense."""
import json
import math
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_backtest as bt
import gl_datahub as dh
import gl_rsi
import gl_screening as gs
from sell_check_service import _build_target_crowding_review
import test_pr_regressions as fixtures


class WilderRsiContractTests(unittest.TestCase):
    def test_pure_rise_drop_flat_short_and_hand_calc(self):
        # Short sample
        self.assertIsNone(gl_rsi.calc_rsi_wilder([10, 11, 12], period=6))
        self.assertEqual(len(gl_rsi.calc_rsi_series_wilder([10, 11, 12], period=6)), 3)

        # Pure rise -> 100.0
        rises = [10.0 + i * 0.5 for i in range(20)]
        self.assertEqual(gl_rsi.calc_rsi_wilder(rises, period=6), 100.0)
        self.assertEqual(gl_rsi.calc_rsi_wilder(rises, period=14), 100.0)
        s14 = gl_rsi.calc_rsi_series_wilder(rises, period=14)
        self.assertEqual(len(s14), 20)
        self.assertTrue(all(x is None for x in s14[:14]))
        self.assertEqual(s14[-1], 100.0)

        # Pure drop -> 0.0
        drops = [50.0 - i * 0.5 for i in range(20)]
        self.assertEqual(gl_rsi.calc_rsi_wilder(drops, period=6), 0.0)
        self.assertEqual(gl_rsi.calc_rsi_wilder(drops, period=14), 0.0)

        # Flat -> None (never 50 or 100)
        flats = [10.0] * 20
        self.assertIsNone(gl_rsi.calc_rsi_wilder(flats, period=6))
        self.assertIsNone(gl_rsi.calc_rsi_wilder(flats, period=14))

        # Hand-calculated Wilder RSI6: 7 closes, 6 diffs: +1, -1, +2, 0, +1, -1
        # avg_gain = 4/6, avg_loss = 2/6, RS = 2 -> RSI = 100 - 100/3 = 66.67
        sample = [10.0, 11.0, 10.0, 12.0, 12.0, 13.0, 12.0]
        self.assertEqual(gl_rsi.calc_rsi_wilder(sample, period=6), 66.67)
        # Step 8: close=14 -> diff=+2 -> avg_gain=(4/6*5+2)/6=16/18, avg_loss=(2/6*5)/6=10/36=5/18
        # RS = 16/5 = 3.2 -> RSI = 100 - 100/4.2 = 76.19
        sample2 = sample + [14.0]
        self.assertEqual(gl_rsi.calc_rsi_wilder(sample2, period=6), 76.19)


class DatahubRsiOutputTests(unittest.TestCase):
    def _mock_bars(self, closes):
        start = datetime(2026, 11, 1)
        rows = []
        for i, c in enumerate(closes):
            d = (start + timedelta(days=i)).strftime("%Y-%m-%d")
            rows.append({
                "date": d, "open": c, "high": c * 1.01, "low": c * 0.99,
                "close": c, "volume": 100000,
            })
        return pd.DataFrame(rows)

    def test_pure_rise_reports_100_not_50_and_flat_reports_none(self):
        host = SimpleNamespace(
            _tushare_api=lambda *a, **k: None,
            _sina_kline=lambda symbol, datalen=120: self._current_bars,
            _ak_index_daily=lambda *a, **k: None,
            _PTA_AVAILABLE=False,
            ta=None,
        )
        with patch.object(dh, "_host", return_value=host):
            # Pure rise: 20 bars
            self._current_bars = self._mock_bars([10.0 + i * 0.2 for i in range(20)])
            res_rise = dh.get_kline_with_indicators("600000", days=20)
            self.assertEqual(res_rise["latest"]["RSI6"], 100.0)
            self.assertEqual(res_rise["latest"]["RSI"], 100.0)
            self.assertEqual(res_rise["latest"]["RSI14"], 100.0)
            self.assertEqual(res_rise["summary"]["RSI口径"], "Wilder6/Wilder14")

            # Flat: 20 bars
            self._current_bars = self._mock_bars([10.0] * 20)
            res_flat = dh.get_kline_with_indicators("600000", days=20)
            self.assertIsNone(res_flat["latest"]["RSI6"])
            self.assertIsNone(res_flat["latest"]["RSI"])
            self.assertIsNone(res_flat["latest"]["RSI14"])
            self.assertEqual(res_flat["summary"]["RSI状态"], "数据不足")


class ScreeningAndRdPrecisionTests(unittest.TestCase):
    def test_rd_ratio_preserves_precision_and_blocks_4_96_rounding_pass(self):
        ns = {
            "_ts_code": lambda s: s + ".SH",
            "_tushare_api": lambda *a, **k: {
                "fields": ["end_date", "revenue", "rd_exp"],
                "items": [["20251231", 100.0, 4.96]],
            },
        }
        fixtures.functions_from(BASE / "gl_screening.py", ["_get_rd_ratio"], ns)
        self.assertEqual(ns["_get_rd_ratio"]("600000"), 4.96)

        with patch.object(gs, "_get_daily_basic", return_value={
            "total_mv": 2_000_000, "pe_ttm": 18, "pb": 2.0, "close": 10.6,
        }), patch.object(gs, "_get_industry", return_value="半导体"), \
             patch.object(gs, "_get_valuation_percentile", return_value=None), \
             patch.object(gs, "_get_fina_indicator_v4", return_value={
                 "end_date": "20251231", "roe": 15, "or_yoy": 12,
                 "netprofit_yoy": 15, "debt_to_assets": 30,
             }), patch.object(gs, "_get_rd_ratio", return_value=4.96), \
             patch.object(gs, "get_kline_with_indicators", return_value={
                 "symbol": "600000",
                 "latest": {
                     "收盘": 10.6, "MA5": 10.2, "MA20": 9.8, "MA60": 9.2,
                     "MACD柱": 0.1, "BOLL上": 10.5, "振幅": 2.0, "量比20": 1.1,
                     "RSI6": None, "RSI": None,
                 },
                 "summary": {"均线排列": "多头排列"},
             }):
            res = gs.stock_screen("600000")
            self.assertEqual(res["Q5_安全垫"]["state"], "FAIL")
            self.assertFalse(res["Q5_安全垫"]["pass"])
            # RSI6=None must not crash and must not allow band_walk_calm pass
            self.assertTrue(any("RSI6数据不足" in w for w in res["warnings"]))
            self.assertTrue(any("布林上轨" in r for r in res["rejected_by"]))


class SellCheckAndBacktestRsiTests(unittest.TestCase):
    def test_sell_check_flat_bars_return_unverified_not_100(self):
        base_result = {
            "execution": {"reference_price": 60.0},
            "position": {"target": 60.0},
            "exit_plan": {"plan": {"target": 60.0}},
        }
        bars = [{"close": 60.0, "high": 60.5, "low": 59.5, "vol": 1000}] * 7
        rv = _build_target_crowding_review(
            base_result, {"groups": {"recent_price_volume": {"bars": bars}}}
        )
        self.assertIsNone(rv["metrics"]["rsi6"])
        self.assertEqual(rv["status"], "near_target_unverified")

    def test_backtest_rsi_pure_rise_generates_sell_signal(self):
        df = pd.DataFrame({
            "close": [10.0 + i * 0.5 for i in range(25)],
            "open": [10.0 + i * 0.5 for i in range(25)],
            "high": [10.2 + i * 0.5 for i in range(25)],
            "low": [9.8 + i * 0.5 for i in range(25)],
            "volume": [10000] * 25,
        })
        out = bt._gen_signals(df, "rsi")
        self.assertEqual(out["RSI"].iloc[-1], 100.0)
        self.assertFalse(math.isnan(out["RSI"].iloc[-1]))
        self.assertEqual(int(out["signal"].iloc[-1]), -1)


class SectorPrefetchAndDiagnosticsTests(unittest.TestCase):
    def test_prefetch_accepts_21_rows_and_sanitizes_diagnostic_reason(self):
        industries = [[f"8010{i:02d}.SI", f"行业{i}"] for i in range(31)]
        start = datetime(2026, 10, 1)
        rows21 = [
            {"date": (start + timedelta(days=i)).strftime("%Y%m%d"), "close": 100.0 + i}
            for i in range(21)
        ]
        with patch.object(dh, "_sw_hist", return_value=rows21):
            res = dh._prefetch_sw_histories(industries)
            self.assertEqual(len(res), 31)
            self.assertEqual(len(res[0]), 21)

        runner = Mock(return_value=SimpleNamespace(
            stdout=json.dumps({"error": "industry calendar unavailable SECRET_TOKEN"}),
            stderr="", returncode=0,
        ))
        ns = {
            "subprocess": SimpleNamespace(
                run=runner, TimeoutExpired=subprocess.TimeoutExpired
            ),
            "sys": sys, "os": __import__("os"), "json": json,
            "PLUGIN_DIR": str(BASE),
        }
        fixtures.functions_from(BASE / "gl_datahub.py", ["get_sector_ranking"], ns)
        out = ns["get_sector_ranking"]()
        self.assertEqual(out["error_code"], "sector_source_unavailable")
        self.assertEqual(out["diagnostic_reason"], "calendar_unavailable")
        self.assertNotIn("SECRET_TOKEN", json.dumps(out))


class MonitoringMissingRiskWithQuoteIssueTests(unittest.TestCase):
    def test_unverified_quote_still_reports_missing_stop_loss(self):
        import test_position_risk_unknown as pru
        import test_scan_position_coverage as cov

        helper = pru.PositionRiskUnknownTests("test_missing_and_null_risk_fields_are_explicit_unknown")
        self.addCleanup(helper.doCleanups)
        orig_ns = cov.ScanPositionCoverage.namespace

        def stale_ns(self_cov, positions):
            ns, spot = orig_ns(self_cov, positions)
            spot.return_value = spot.return_value.drop(columns=["时间戳"])
            return ns, spot

        with unittest.mock.patch.object(cov.ScanPositionCoverage, "namespace", stale_ns):
            alerts = helper.scan(stop_loss=None, target=12)
        self.assertTrue(alerts)
        types = alerts[0]["anomaly_types"]
        self.assertIn("数据缺失", types)
        self.assertIn("风控参数缺失", types)
        self.assertEqual(alerts[0]["severity"], "high")


if __name__ == "__main__":
    unittest.main()
