"""Real booking failure contracts; AST functions, synthetic ledgers only."""
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from test_pr_regressions import functions_from
from functools import wraps
from filelock import FileLock
from ledger_batch import CommittedOutcomeError
import real_ledger as _real_ledger

BASE = Path(__file__).resolve().parents[1]

class RealTransactionFailures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.paths = {
            "POSITIONS_PATH": self.root / "positions.json",
            "TRADES_PATH": self.root / "trades.json",
            "ACCOUNT_PATH": self.root / "account.json",
        }
        self.ns = {
            "json": json, "os": os, "datetime": datetime,
            "wraps": wraps,
            "_real_ledger": _real_ledger,
            "CommittedOutcomeError": CommittedOutcomeError,
            "DATA_LOCK": FileLock(str(self.root / "synthetic.lock")),
            "read_fee_config": lambda: {},
            "_load_risk_config": lambda: {},
            "_risk_gate_check": lambda *a, **k: None,
            "_calc_fees": lambda *a: {"total_fee": 5},
            "_get_name": lambda s: "TEST",
            **{key: str(path) for key, path in self.paths.items()},
        }
        functions_from(BASE / "main.py", [
            "synchronized_data", "real_ledger_transaction",
            "read_positions", "save_positions",
            "read_trades", "save_trades",
            "read_account", "save_account",
            "position_add", "position_close",
        ], self.ns)
        self.paths["POSITIONS_PATH"].write_text(
            json.dumps({"positions": []}), encoding="utf-8")
        self.paths["TRADES_PATH"].write_text("[]", encoding="utf-8")
        self.paths["ACCOUNT_PATH"].write_text(json.dumps({
            "total_capital": 10000, "available_cash": 10000}),
            encoding="utf-8")

    def snapshot(self):
        return {key: path.read_bytes()
                for key, path in self.paths.items()}

    def test_buy_cash_failure_preserves_all_ledgers(self):
        before = self.snapshot()
        def fail(*args, **kwargs):
            raise OSError("synthetic cash write failure")
        with patch.dict(self.ns, {"save_account": fail}):
            with self.assertRaises(OSError):
                self.ns["position_add"](
                    "600000", "TEST", 10, 100, 9, 12)
        self.assertEqual(before, self.snapshot(),
                         "failed buy left partially booked ledgers")

    def test_sell_position_failure_preserves_all_ledgers(self):
        self.paths["POSITIONS_PATH"].write_text(json.dumps({
            "positions": [{
                "symbol": "600000", "name": "TEST", "status": "active",
                "shares": 200, "cost": 10,
                "entry_date": "2020-01-01",
            }]}), encoding="utf-8")
        before = self.snapshot()
        def fail(*args, **kwargs):
            raise OSError("synthetic position write failure")
        with patch.dict(self.ns, {"save_positions": fail}):
            with self.assertRaises(OSError):
                self.ns["position_close"]("600000", 11, shares=100)
        self.assertEqual(before, self.snapshot(),
                         "failed sell left a trade without matching position")

if __name__ == "__main__":
    unittest.main()