"""#43 买入双轨与到价拥挤度评估隔离单测（纯内存 mock，不触碰生产账本或网络）。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_screening as gs
from sell_check_service import _build_target_crowding_review


def _mock_basic(mv_wan=2_000_000, pe=15.0, pb=2.0, close=10.2):
    return {
        "trade_date": "20261210", "total_mv": mv_wan,
        "pe_ttm": pe, "pb": pb, "dv_ttm": 2.5, "close": close,
    }


def _mock_fina():
    return {
        "ann_date": "20261030", "end_date": "20260930",
        "roe": 15.0, "roe_used": 15.0, "or_yoy": 18.0, "debt_to_assets": 40.0,
        "grossprofit_margin": 35.0, "ocf_to_opincome": 0.8,
        "rd_exp": 0.0, "revenue": 100.0,
    }


class TestR43EntryExit(unittest.TestCase):
    def _run_screen(self, latest_overrides):
        latest = {
            "日期": "2026-12-10", "开盘": 10.0, "收盘": 10.2,
            "涨跌幅": 2.0, "振幅": 2.5, "量比20": 1.1,
            "地量比60": 0.9, "BIAS20": 2.0,
            "MA5": 10.0, "MA10": 9.8, "MA20": 9.6, "MA60": 9.0,
            "MACD柱": 0.1, "RSI": 55.0, "BOLL上": 10.5, "BOLL中": 9.6, "BOLL下": 8.7,
            "ATR": 0.3,
        }
        latest.update(latest_overrides)
        kline = {"latest": latest, "summary": {"均线排列": "多头排列"}}
        with patch.object(gs, "_get_industry", return_value="食品"), \
             patch.object(gs, "_get_daily_basic", return_value=_mock_basic(close=latest["收盘"])), \
             patch.object(gs, "_get_fina_indicator_v4", return_value=_mock_fina()), \
             patch.object(gs, "_get_valuation_percentile", return_value={"pe_ttm": {"percentile": 30}, "pb": {"percentile": 30}, "data_points": 300}), \
             patch.object(gs, "get_kline_with_indicators", return_value=kline):
            return gs.stock_screen("600001")

    def test_band_walk_calm_passes_with_warning_while_crowded_rejects(self):
        # 温和沿上轨推升: close > BOLL上, 振幅<=3.5, 量比20<=1.5, RSI<=65 -> PASS + band_walk_calm
        calm = self._run_screen({"收盘": 10.6, "BOLL上": 10.5, "振幅": 2.8, "量比20": 1.2, "RSI": 58.0})
        self.assertEqual(calm["verdict"], "PASS")
        self.assertTrue(any("band_walk_calm" in w for w in calm["warnings"]))

        # 拥挤破上轨: close > BOLL上, 振幅=6.5, 量比20=2.3 -> REJECT
        crowded = self._run_screen({"收盘": 10.6, "BOLL上": 10.5, "振幅": 6.5, "量比20": 2.3, "RSI": 60.0})
        self.assertEqual(crowded["verdict"], "REJECT")
        self.assertTrue(any("布林上轨" in r for r in crowded["rejected_by"]))

    def test_crowded_spike_rejected_even_inside_bollinger(self):
        # R7: 涨跌幅>=3% 且 量比20>2.0 且 振幅>6.0 -> REJECT
        spike = self._run_screen({"收盘": 10.4, "BOLL上": 10.8, "涨跌幅": 5.2, "振幅": 7.1, "量比20": 2.6, "RSI": 60.0})
        self.assertEqual(spike["verdict"], "REJECT")
        self.assertTrue(any("放量高振幅拥挤暴涨" in r for r in spike["rejected_by"]))

    def test_oversold_screen_pass_and_reject_with_provenance(self):
        kline_pass = {
            "latest": {
                "日期": "2026-12-10", "开盘": 10.0, "收盘": 10.2,
                "BIAS20": -12.5, "RSI": 18.0, "BOLL下": 10.3, "BOLL中": 11.6, "MA20": 11.6,
                "地量比60": 0.55, "ATR": 0.4,
            }
        }
        with patch.object(gs, "_get_daily_basic", return_value=_mock_basic(mv_wan=2_500_000, pe=14.5)), \
             patch.object(gs, "get_kline_with_indicators", return_value=kline_pass):
            res = gs.oversold_screen("600001")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["pass_count"], 1)
        item = res["passed"][0]
        self.assertEqual(item["entry_mode"], "mean_reversion")
        tpl = item["exit_plan_template"]
        self.assertEqual(tpl["time_stop_days"], 15)
        self.assertEqual(tpl["suggested_risk_budget_pct"], 1.0)
        self.assertAlmostEqual(tpl["wide_stop_loss"], 8.8, places=2)
        self.assertEqual(tpl["mean_reversion_target"], 11.6)
        self.assertIn("Liu, Stambaugh & Yuan", res["provenance"]["mv_and_quality"])

        # 阴线未止跌 -> REJECT
        kline_fail = {"latest": {**kline_pass["latest"], "开盘": 10.5, "收盘": 10.2}}
        with patch.object(gs, "_get_daily_basic", return_value=_mock_basic(mv_wan=2_500_000, pe=14.5)), \
             patch.object(gs, "get_kline_with_indicators", return_value=kline_fail):
            res2 = gs.oversold_screen("600001")
        self.assertEqual(res2["pass_count"], 0)
        self.assertTrue(any("阴线未止跌" in g for g in res2["items"][0]["failed_gates"]))

    def test_target_crowding_review_crowded_vs_calm(self):
        base_result = {
            "execution": {"reference_price": 60.0},
            "position": {"target": 60.0},
            "exit_plan": {"plan": {"target": 60.0}},
        }
        # 构造连涨 7 根 + 末根高振幅放量 -> crowded_trim_half
        bars_crowd = [
            {"close": 50 + i, "high": 50.5 + i, "low": 49.5 + i, "vol": 1000}
            for i in range(6)
        ] + [{"close": 60.0, "high": 61.5, "low": 57.5, "vol": 2800}]
        rv_crowd = _build_target_crowding_review(base_result, {"groups": {"recent_price_volume": {"bars": bars_crowd}}})
        self.assertEqual(rv_crowd["status"], "crowded_trim_half")
        self.assertIn("R2回测", rv_crowd["provenance"])

        # 构造温和低振幅缩量推升 -> calm_trail_hold
        bars_calm = [
            {"close": 58.0 + i * 0.2, "high": 58.3 + i * 0.2, "low": 57.8 + i * 0.2, "vol": 1000}
            for i in range(6)
        ] + [{"close": 60.0, "high": 60.5, "low": 59.5, "vol": 1100}]
        rv_calm = _build_target_crowding_review(base_result, {"groups": {"recent_price_volume": {"bars": bars_calm}}})
        self.assertEqual(rv_calm["status"], "calm_trail_hold")


if __name__ == "__main__":
    unittest.main()
