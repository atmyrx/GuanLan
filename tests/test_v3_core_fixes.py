"""v3.0 Batch-1 core fix regressions; pure memory/tempfile, zero network or live ledger."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_screening as gs
from sell_check_service import _build_target_crowding_review
import test_pr_regressions as fixtures


class MarketFactorUnknownTests(unittest.TestCase):
    def test_bull_range_bear_and_unknown(self):
        with patch.object(gs, "market_check", return_value={"trend": "多头排列"}):
            self.assertEqual(gs._market_factor("600000"), (1.0, "多头排列", None))

        with patch.object(gs, "market_check", return_value={"trend": "交叉缠绕/震荡"}):
            self.assertEqual(gs._market_factor("600000"), (0.7, "交叉缠绕/震荡", None))

        with patch.object(gs, "market_check", return_value={"trend": "空头排列"}):
            self.assertEqual(gs._market_factor("600000", full_check=False), (0.5, "空头排列", None))

        with patch.object(gs, "market_check", return_value={"trend": "空头排列"}), \
             patch.object(gs, "_exemption_check", return_value={"exempt": False, "proofs": {}}):
            mf, trend, ex = gs._market_factor("600000", full_check=True)
            self.assertIsNone(mf)
            self.assertEqual(trend, "空头排列")
            self.assertFalse(ex["exempt"])

        for bad in ({"error": "tushare timeout"}, {}, None):
            with patch.object(gs, "market_check", return_value=bad):
                mf, trend, err = gs._market_factor("600000")
                self.assertIsNone(mf)
                self.assertIsNone(trend)
                self.assertIsInstance(err, dict)
                self.assertTrue(err.get("error"))

        with patch.object(gs, "market_check", side_effect=RuntimeError("boom")):
            mf, trend, err = gs._market_factor("600000")
            self.assertIsNone(mf)
            self.assertIsNone(trend)
            self.assertIn("market_check_exception", err["error"])


class RiskGateAndSizingV3Tests(unittest.TestCase):
    def setUp(self):
        self.account = {"total_capital": 20000, "available_cash": 10000}
        self.cfg = {"single_trade_risk_pct": 0.02, "daily_circuit_breaker_pct": 0.03}
        self.market_result = (1.0, "多头排列", None)
        self.ns = {
            "read_account": lambda: self.account,
            "get_kline_with_indicators": lambda *a, **k: {
                "latest": {"ATR": 0.5, "收盘": 10}
            },
            "_market_factor": lambda *a, **k: self.market_result,
            "_consecutive_loss_count": lambda *a: 0,
            "_today_realized_loss": lambda *a: 0,
            "read_fee_config": lambda: {
                "stock_rate": 0.0002854, "etf_rate": 0.00025, "minimum": 5
            },
        }
        fixtures.functions_from(
            BASE / "main.py",
            ["_calc_fees", "_planned_buy_costs", "_position_size", "_risk_gate_check"],
            self.ns,
        )

    def test_gate_distinguishes_unknown_market_from_bear_unexempted(self):
        self.market_result = (None, None, {"error": "tushare timeout"})
        res_unk = self.ns["_risk_gate_check"](
            "000001", 10, 100, 9, self.cfg,
            ledger={"trades": [], "capital": 20000, "positions": []},
        )
        self.assertEqual(res_unk["status"], "rejected")
        self.assertEqual(res_unk["gate"], "market_regime_unavailable")
        self.assertEqual(res_unk["calc"]["error"], "tushare timeout")

        self.market_result = (None, "空头排列", {"proofs": {"p1": False}})
        res_bear = self.ns["_risk_gate_check"](
            "000001", 10, 100, 9, self.cfg,
            ledger={"trades": [], "capital": 20000, "positions": []},
        )
        self.assertEqual(res_bear["status"], "rejected")
        self.assertEqual(res_bear["gate"], "market_regime")

    def test_position_size_unknown_market_errors_without_ceiling(self):
        self.market_result = (None, None, {"error": "network down"})
        res = self.ns["_position_size"]("000001", cfg=self.cfg)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "market_regime_unavailable")
        self.assertNotIn("result", res)

    def test_position_size_skip_cash_preserves_opportunity_and_shortfall(self):
        self.account.update(total_capital=6000, available_cash=1004.99)
        res = self.ns["_position_size"]("000001", cfg=self.cfg)["result"]
        self.assertEqual(res["verdict"], "SKIP_CASH")
        self.assertEqual(res["shares_final"], 0)
        self.assertEqual(res["cash_needed"], 0)
        self.assertEqual(res["min_lot_cash_needed"], 1005.0)
        self.assertEqual(res["cash_shortfall"], 0.01)
        self.assertTrue(res["opportunity_preserved"])
        self.assertFalse(res["requires_weak_market_exemption"])
        self.assertIsNone(res["exemption_verified"])

    def test_position_size_bear_marks_unverified_exemption(self):
        self.market_result = (0.5, "空头排列", None)
        self.account.update(total_capital=20000, available_cash=10000)
        res = self.ns["_position_size"]("000001", cfg=self.cfg)["result"]
        self.assertTrue(res["requires_weak_market_exemption"])
        self.assertIs(res["exemption_verified"], False)
        self.assertEqual(res["market_factor"], 0.5)


class TargetCrowdingReviewV3Tests(unittest.TestCase):
    def setUp(self):
        self.base_result = {
            "execution": {"reference_price": 60.0},
            "position": {"target": 60.0},
            "exit_plan": {"plan": {"target": 60.0}},
        }

    def test_missing_amp_and_vol_returns_unverified_even_with_high_rsi(self):
        # Only close provided -> amp_pct=None and vol_ratio=None, rsi6 computed as 100.0
        bars = [{"close": 50.0 + i} for i in range(7)]
        rv = _build_target_crowding_review(
            self.base_result, {"groups": {"recent_price_volume": {"bars": bars}}}
        )
        self.assertEqual(rv["status"], "near_target_unverified")

        # Explicit high rsi6 with missing high/low/vol
        rv2 = _build_target_crowding_review(
            self.base_result,
            {
                "groups": {
                    "recent_price_volume": {"bars": [{"close": 60.0}, {"close": 60.0}, {"close": 60.0}]},
                    "fundamental_review": {"details": {"RSI6": 80.0}},
                }
            },
        )
        self.assertEqual(rv2["status"], "near_target_unverified")

    def test_high_amp_or_vol_below_rsi70_returns_mixed_not_calm(self):
        bars = [
            {"close": 59.0, "high": 59.5, "low": 58.5, "vol": 1000},
            {"close": 59.5, "high": 60.0, "low": 59.0, "vol": 1000},
            {"close": 60.0, "high": 62.5, "low": 57.74, "vol": 2100},  # amp ~8%, vol_ratio ~1.54
        ]
        rv = _build_target_crowding_review(
            self.base_result,
            {
                "groups": {
                    "recent_price_volume": {"bars": bars},
                    "fundamental_review": {"details": {"RSI6": 69.0}},
                }
            },
        )
        self.assertEqual(rv["status"], "near_target_mixed")

    def test_calm_low_amp_low_vol_remains_calm_even_when_rsi100(self):
        bars_calm = [
            {"close": 58.0 + i * 0.2, "high": 58.3 + i * 0.2, "low": 57.8 + i * 0.2, "vol": 1000}
            for i in range(6)
        ] + [{"close": 60.0, "high": 60.5, "low": 59.5, "vol": 1100}]
        rv = _build_target_crowding_review(
            self.base_result, {"groups": {"recent_price_volume": {"bars": bars_calm}}}
        )
        self.assertEqual(rv["status"], "calm_trail_hold")


class PaperEventIdV3Tests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PaperRegression(
            methodName="test_zero_conviction_is_recorded"
        )
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.paper = self.fixture.paper
        self.host = self.fixture.host

    def _read_trades(self):
        lines = Path(self.paper.P_TRADES).read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def test_buy_partial_full_close_and_replay_event_ids(self):
        buy_params = dict(self.fixture.params, shares=200, request_id="v3:buy:1")
        buy1 = self.paper.handle("paper_buy", buy_params, "600000", {}, host=self.host)
        self.assertEqual(buy1["status"], "added", buy1)
        self.assertTrue(buy1["event_id"].startswith("evt.paper."))

        buy_replay = self.paper.handle("paper_buy", buy_params, "600000", {}, host=self.host)
        self.assertEqual(buy_replay["event_id"], buy1["event_id"])

        with patch.object(self.paper, "_t1_sellable", return_value=(True, False)):
            p_sell1 = {"intent": "partial_profit", "shares": 100, "request_id": "v3:sell:1"}
            sell1 = self.paper.handle("paper_sell", p_sell1, "600000", {}, host=self.host)
            self.assertEqual(sell1["status"], "closed", sell1)
            self.assertEqual(sell1["remaining_shares"], 100)
            self.assertTrue(sell1["event_id"].startswith("evt.paper."))

            sell1_replay = self.paper.handle("paper_sell", p_sell1, "600000", {}, host=self.host)
            self.assertEqual(sell1_replay["event_id"], sell1["event_id"])

            p_sell2 = {"intent": "target_hit", "shares": 100, "request_id": "v3:sell:2"}
            sell2 = self.paper.handle("paper_sell", p_sell2, "600000", {}, host=self.host)
            self.assertEqual(sell2["status"], "closed", sell2)
            self.assertTrue(sell2["position_closed"])
            self.assertTrue(sell2["event_id"].startswith("evt.paper."))

        ids = [buy1["event_id"], sell1["event_id"], sell2["event_id"]]
        self.assertEqual(len(set(ids)), 3)
        trades = self._read_trades()
        self.assertEqual([t.get("event_id") for t in trades], ids)


if __name__ == "__main__":
    unittest.main()
