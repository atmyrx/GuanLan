"""Shared fee-engine configuration wiring, synthetic environment only."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from test_pr_regressions import functions_from
from test_gl_config import cfg

BASE = Path(__file__).resolve().parents[1]


class FeeConfiguration(unittest.TestCase):
    def calculate(self, env, symbol, price, shares, side):
        ns = {"read_fee_config": cfg.read_fee_config}
        functions_from(BASE / "main.py", ["_calc_fees"], ns)
        with patch.dict(os.environ, env, clear=True):
            return ns["_calc_fees"](symbol, price, shares, side)

    def test_defaults_match_existing_engine(self):
        for symbol in ("600000", "000001", "510300", "159915"):
            for side in ("buy", "sell"):
                with self.subTest(symbol=symbol, side=side):
                    amount = 100000
                    etf = symbol.startswith(("5", "159"))
                    commission = max(
                        amount * (.00025 if etf else .0002854), 5)
                    stamp = amount * .0005 if side == "sell" and not etf else 0
                    transfer = amount * .00001 if symbol.startswith(
                        ("6", "5", "9", "11", "13")) else 0
                    expected = {
                        "comm_fee": round(commission, 2),
                        "stamp_tax": round(stamp, 2),
                        "transfer_fee": round(transfer, 2),
                        "total_fee": round(commission + stamp + transfer, 2)}
                    self.assertEqual(self.calculate(
                        {}, symbol, 10, 10000, side), expected)

    def test_stock_and_etf_rates_are_independent(self):
        env = {"BROKER_COMMISSION_STOCK": ".001",
               "BROKER_COMMISSION_ETF": ".002",
               "BROKER_MIN_COMMISSION": "0"}
        self.assertEqual(self.calculate(
            env, "600000", 10, 1000, "buy")["comm_fee"], 10)
        self.assertEqual(self.calculate(
            env, "510300", 10, 1000, "buy")["comm_fee"], 20)

    def test_minimum_commission_is_configurable(self):
        self.assertEqual(self.calculate(
            {"BROKER_MIN_COMMISSION": "8"},
            "600000", 10, 100, "buy")["comm_fee"], 8)

    def test_invalid_configuration_stops_calculation(self):
        with self.assertRaises(cfg.ConfigError):
            self.calculate({"BROKER_COMMISSION_STOCK": "nan"},
                           "600000", 10, 100, "buy")


if __name__ == "__main__":
    unittest.main()