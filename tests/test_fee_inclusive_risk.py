"""Fee-aware sizing and gates; no disk ledger, network, or live fee config."""
import unittest
from decimal import Decimal
from pathlib import Path

from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class FeeInclusiveRiskTests(unittest.TestCase):
    def setUp(self):
        self.account = {"total_capital": 20000, "available_cash": 10000}
        self.cfg = {"single_trade_risk_pct": .02, "daily_circuit_breaker_pct": .03}
        self.ns = {
            "read_account": lambda: self.account,
            "get_kline_with_indicators": lambda *a, **k: {
                "latest": {"ATR": .5, "收盘": 10}},
            "_market_factor": lambda *a, **k: (1, "test", {}),
            "_consecutive_loss_count": lambda *a: 0,
            "_today_realized_loss": lambda *a: 0,
            "read_fee_config": lambda: {
                "stock_rate": .0002854, "etf_rate": .00025, "minimum": 5},
        }
        functions_from(BASE / "main.py", [
            "_calc_fees", "_planned_buy_costs", "_position_size",
            "_risk_gate_check"], self.ns)

    def size(self, capital, cash):
        self.account.update(total_capital=capital, available_cash=cash)
        return self.ns["_position_size"]("000001", cfg=self.cfg)["result"]

    def gate(self, capital, *, positions=(), override=None, **kwargs):
        return self.ns["_risk_gate_check"](
            "000001", 10, 100, 9, self.cfg, override=override,
            ledger={"trades": [], "capital": capital, "positions": list(positions)},
            **kwargs)

    def test_exact_cash_boundary_and_zero_shares_when_one_cent_short(self):
        rejected = self.size(6000, 1004.99)
        self.assertEqual((rejected["verdict"], rejected["shares_final"],
                          rejected["cash_needed"]), ("SKIP_CASH", 0, 0))
        accepted = self.size(6000, 1005)
        self.assertEqual((accepted["verdict"], accepted["shares_final"],
                          accepted["cash_needed"]), ("OK", 100, 1005))

    def test_cash_downsize_finds_maximum_affordable_whole_lot(self):
        result = self.size(20000, 3004.99)
        self.assertEqual((result["verdict"], result["shares_final"],
                          result["cash_needed"]), ("DOWNSIZE_CASH", 200, 2005))

    def test_fees_reduce_risk_lots_and_single_gate_matches_sizer(self):
        result = self.size(10000, 10000)
        self.assertEqual((result["raw_shares"], result["shares_final"]), (200, 100))
        self.assertEqual(result["final_risk_amount"], 110.45)
        self.assertEqual(self.size(5000, 10000)["verdict"], "SKIP_SIGNAL")
        self.assertEqual(self.gate(5000)["calc"]["risk_amount"], 110.45)
        self.assertIsNone(self.gate(5522.5))

    def test_existing_cost_includes_buy_fee_but_exit_fee_consumes_budget(self):
        held = {"symbol": "000002", "status": "active", "shares": 100,
                "cost": 10, "stop_loss": 10}
        rejected = self.gate(1900, positions=[held], override={"override_budget": True})
        self.assertEqual(rejected["calc"]["open_risk"], 5.5)
        self.assertEqual(rejected["calc"]["total_risk"], 115.95)

    def test_merged_basis_is_not_charged_another_buy_fee(self):
        self.assertIsNone(self.gate(5300, buy_fee=0))
        self.assertEqual(self.gate(5300)["calc"]["buy_fee_added"], 5)
        self.assertEqual(self.gate(5300, buy_fee=Decimal("6.25"))[
            "calc"]["risk_amount"], 111.7)

    def test_fee_failure_is_not_counted_as_zero(self):
        self.ns["_calc_fees"] = lambda *a: {}
        self.assertEqual(self.gate(20000)["gate"], "fee_estimate_unavailable")
        self.assertEqual(self.ns["_position_size"]("000001", cfg=self.cfg)["status"],
                         "error")


if __name__ == "__main__":
    unittest.main()