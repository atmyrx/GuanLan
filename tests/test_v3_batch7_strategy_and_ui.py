"""Batch 7 isolated regression tests: 3 strategy decisions + UI wiring sanity.

Zero network calls, zero live/paper ledger writes.
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_screening as gs


def _mock_basic(mv_wan=2_000_000, pe=15.0, pb=2.0, close=10.2):
    return {
        "trade_date": "20261218",
        "total_mv": mv_wan,
        "pe_ttm": pe,
        "pb": pb,
        "dv_ttm": 2.5,
        "close": close,
    }


def _mock_fina(roe=15.0, ocf_to_or=0.25):
    return {
        "ann_date": "20261030",
        "end_date": "20260930",
        "roe": roe,
        "roe_used": roe,
        "or_yoy": 18.0,
        "debt_to_assets": 40.0,
        "grossprofit_margin": 35.0,
        "ocf_to_opincome": 0.8,
        "ocf_to_or": ocf_to_or,
        "rd_exp": 0.0,
        "revenue": 100.0,
    }


class TestV3Batch7StrategyDecisions(unittest.TestCase):
    def _run_stock_screen(self, latest_overrides):
        latest = {
            "日期": "2026-12-18",
            "开盘": 10.0,
            "收盘": 10.2,
            "涨跌幅": 2.0,
            "振幅": 2.5,
            "量比20": 1.1,
            "地量比60": 0.9,
            "BIAS20": 2.0,
            "MA5": 10.0,
            "MA10": 9.8,
            "MA20": 9.6,
            "MA60": 9.0,
            "MACD柱": 0.1,
            "RSI6": 55.0,
            "RSI": 55.0,
            "BOLL上": 10.5,
            "BOLL中": 9.6,
            "BOLL下": 8.7,
            "ATR": 0.3,
        }
        latest.update(latest_overrides)
        kline = {"latest": latest, "summary": {"均线排列": "多头排列"}}
        with patch.object(gs, "_get_industry", return_value="食品"), \
             patch.object(gs, "_get_daily_basic", return_value=_mock_basic(close=latest["收盘"])), \
             patch.object(gs, "_get_fina_indicator_v4", return_value=_mock_fina()), \
             patch.object(
                 gs,
                 "_get_valuation_percentile",
                 return_value={"pe_ttm": {"percentile": 30}, "pb": {"percentile": 30}, "data_points": 300},
             ), \
             patch.object(gs, "get_kline_with_indicators", return_value=kline):
            return gs.stock_screen("600001")

    def test_rsi6_cap_tightened_to_60_and_entry_mode_trend(self):
        # RSI6=58 passes and tags entry_mode=trend
        p = self._run_stock_screen({"RSI6": 58.0, "RSI": 58.0})
        self.assertEqual(p["verdict"], "PASS")
        self.assertEqual(p["entry_mode"], "trend")

        # RSI6=62 must now be rejected under tightened cap 60
        r = self._run_stock_screen({"RSI6": 62.0, "RSI": 62.0})
        self.assertEqual(r["verdict"], "REJECT")
        self.assertEqual(r["entry_mode"], "trend")
        self.assertTrue(any(">60" in msg for msg in r["rejected_by"]))

        # Calm Bollinger band walk also enforces RSI6 <= 60
        w_reject = self._run_stock_screen({
            "收盘": 10.6, "BOLL上": 10.5, "振幅": 2.5, "量比20": 1.1, "RSI6": 62.0, "RSI": 62.0
        })
        self.assertEqual(w_reject["verdict"], "REJECT")
        self.assertFalse(any("band_walk_calm" in w for w in w_reject["warnings"]))

        # Params provenance updated consistently
        self.assertEqual(gs.FRAMEWORK_V4_PARAMS["calibration_20260908"]["rsi6_max"], 60)
        self.assertEqual(gs.FRAMEWORK_V4_PARAMS["calibration_20261211_r43"]["rsi6_max_keep"], 60)
        self.assertEqual(gs.FRAMEWORK_V4_PARAMS["calibration_20261211_r43"]["band_walk_calm"]["rsi6_max"], 60)

    def test_oversold_screen_mode_both_deduplicates_passed_symbols(self):
        kline_map = {
            # 600001 passes BOTH short_rebound and quality_mispriced
            "600001": {
                "latest": {
                    "日期": "2026-12-18", "开盘": 10.0, "收盘": 10.2,
                    "BIAS20": -12.0, "RSI6": 18.0, "RSI": 18.0,
                    "BOLL下": 10.3, "BOLL中": 11.6, "MA20": 11.6,
                    "地量比60": 0.55, "ATR": 0.4,
                }
            },
            # 600002 passes quality_mispriced only (vol_dry60=0.9 fails short_rebound)
            "600002": {
                "latest": {
                    "日期": "2026-12-18", "开盘": 10.0, "收盘": 9.9,
                    "BIAS20": -6.0, "RSI6": 30.0, "RSI": 30.0,
                    "BOLL下": 9.0, "BOLL中": 10.8, "MA20": 10.8,
                    "地量比60": 0.90, "ATR": 0.4,
                }
            },
        }
        with patch.object(gs, "_get_daily_basic", return_value=_mock_basic(mv_wan=2_500_000, pe=14.0)), \
             patch.object(gs, "get_kline_with_indicators", side_effect=lambda sym, days=80: kline_map[sym]), \
             patch.object(gs, "_get_valuation_percentile", return_value={"pe_ttm": {"percentile": 20}, "pb": {"percentile": 25}, "data_points": 300}), \
             patch.object(gs, "_get_fina_indicator_v4", return_value=_mock_fina(roe=14.0, ocf_to_or=0.2)), \
             patch.object(gs, "_get_industry", return_value="食品"):
            res = gs.oversold_screen(["600001", "600002"], mode="both")

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "both")
        self.assertEqual(res["entry_mode"], "left_side_dual")
        self.assertEqual(res["short_rebound"]["pass_count"], 1)
        self.assertEqual(res["quality_mispriced"]["pass_count"], 2)
        self.assertEqual(res["passed_symbols"], ["600001", "600002"])
        self.assertEqual(res["pass_count"], 2)

        with self.assertRaises(ValueError):
            gs.oversold_screen(["600001"], mode="both", _brief_basis={})

    def test_market_check_bear_guidance_and_exemption_note(self):
        # 60 trading days descending -> MA5 < MA20 < MA60 (bear alignment)
        items = [[f"202610{i:02d}", 4000.0 - (60 - i) * 10.0, -0.5] for i in range(1, 61)]
        fake_res = {"fields": ["trade_date", "close", "pct_chg"], "items": items}
        with patch.object(gs, "_tushare_api", return_value=fake_res), \
             patch("gl_breadth.compute_market_breadth", return_value={"status": "ok", "sample_stocks": 5000}):
            mc = gs.market_check()

        self.assertEqual(mc["trend"], "空头排列")
        self.assertEqual(mc["risk_factor"], 0.5)
        self.assertIn("趋势轨优先严停新", mc["action"])
        self.assertIn("mode=both", mc["action"])

        # _exemption_check attaches empirical note even when external calls fail gracefully
        with patch.object(gs, "_guess_sector", return_value="未知"), \
             patch.object(gs, "sector_rotation", return_value={"error": "offline"}), \
             patch.object(gs, "_sina_kline", return_value=None), \
             patch.object(gs, "get_capital_flow", return_value={"error": "offline"}):
            ex = gs._exemption_check("600001")
        self.assertFalse(ex["exempt"])
        self.assertIn("stop_new", ex["empirical_note"])
        self.assertIn("mode=both", ex["empirical_note"])

    def test_ui_files_contain_batch7_ids(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        app_js = (BASE / "ui" / "app.js").read_text(encoding="utf-8")
        for dom_id in (
            "market-breadth-card",
            "market-breadth-meta",
            "market-breadth-grid",
            "cal-blind-card",
            "cal-blind-note",
            "cal-blind-kpi",
        ):
            self.assertIn(f'id="{dom_id}"', html)
        for js_id in (
            "market-breadth-meta",
            "market-breadth-grid",
            "cal-blind-note",
            "cal-blind-kpi",
        ):
            self.assertIn(f"$('{js_id}')", app_js)
        self.assertIn("sw2021_constituent_composite", app_js)
        self.assertIn("entry_mode", app_js)


if __name__ == "__main__":
    unittest.main()
