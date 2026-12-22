"""Unknown existing exposure must never silently become zero risk."""
import unittest
from pathlib import Path
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class UnknownOpenRiskGate(unittest.TestCase):
    def gate(self, position):
        ns = {
            "_market_factor": lambda *a, **k: (1.0, "synthetic", {}),
            "_consecutive_loss_count": lambda *a: 0,
            "_today_realized_loss": lambda *a: 0,
            "_calc_fees": lambda *a: {"total_fee": 5},
        }
        functions_from(BASE / "main.py", ["_planned_buy_costs", "_risk_gate_check"], ns)
        return ns["_risk_gate_check"](
            "600001", 10, 100, 9,
            {"single_trade_risk_pct": .02,
             "daily_circuit_breaker_pct": .03,
             "monthly_risk_cap_pct": .06},
            ledger={"trades": [], "capital": 100000,
                    "positions": [position]})

    def position(self, **changes):
        row = {"symbol": "600000", "status": "active",
               "cost": 10, "shares": 100, "stop_loss": 9}
        row.update(changes)
        return row

    def test_unknown_stop_is_explicit_exposure_rejection(self):
        for stop in (None, 0, True, -1, float("nan"), float("inf")):
            with self.subTest(stop=repr(stop)):
                result = self.gate(self.position(stop_loss=stop))
                self.assertIsInstance(result, dict)
                self.assertEqual(result["gate"], "open_risk_unknown")
        row = self.position()
        del row["stop_loss"]
        self.assertEqual(self.gate(row)["gate"], "open_risk_unknown")

    def test_known_stop_and_profit_protection_remain_supported(self):
        for stop in (9, 10, 11):
            with self.subTest(stop=stop):
                self.assertIsNone(self.gate(self.position(stop_loss=stop)))

    def test_closed_position_does_not_block_new_proposal(self):
        self.assertIsNone(self.gate(
            self.position(status="closed", stop_loss=None)))


if __name__ == "__main__":
    unittest.main()