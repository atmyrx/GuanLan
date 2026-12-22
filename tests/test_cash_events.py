"""External cash events: no real ledgers, broker access or invented balancing entries."""
import json
import tempfile
import unittest
from pathlib import Path
from filelock import FileLock
from unittest.mock import patch

from cash_events import register
from daily_reconcile import reconcile
from request_receipts import ReceiptConflict

class CashEventTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.paths = tuple(root / name for name in ("positions.json", "trades.json", "account.json"))
        self.lock = FileLock(str(root / "fixture.lock"))
        for p, doc in zip(self.paths, ({"positions": []}, [], {
                "total_capital": 100, "available_cash": 100, "updated": "2026-01-01"})):
            p.write_text(json.dumps(doc), encoding="utf-8")

    def args(self, kind, amount, **extra):
        return dict(request_id="fixture." + kind, event_type=kind, amount=amount,
                    effective_date="2026-01-01", note="synthetic voucher", **extra)

    def submit(self, params):
        return register(self.paths, self.lock, params)

    def snapshot(self):
        return [p.read_bytes() for p in self.paths]

    def test_four_event_types_and_replay_preserve_triangle(self):
        original = self.snapshot()
        for kind, amount, capital, cash, net in (
                ("deposit", "50.00", 150, 150, 0),
                ("withdraw", 20, 130, 130, 0),
                ("dividend", 8.25, 130, 138.25, 8.25),
                ("tax_adjust", 1.65, 130, 136.60, 6.60)):
            args = self.args(kind, amount)
            if kind in ("dividend", "tax_adjust"):
                args["symbol"] = "600000"
            result = self.submit(args)
            self.assertEqual((result["total_capital"], result["available_cash"],
                              result["net_dividends"]), (capital, cash, net))
            snap = self.snapshot()
            self.assertEqual(self.submit(args), result)
            with self.assertRaises(ReceiptConflict):
                self.submit(dict(args, note="different voucher"))
            self.assertEqual(self.snapshot(), snap)
            self.assertTrue(reconcile(self.paths, self.lock)["checks"]["T1_triangle"]["pass"])
        self.assertEqual(original[:2], self.snapshot()[:2])
        self.assertEqual(len(json.loads(self.paths[2].read_bytes())["cash_events"]), 4)

    def test_invalid_rejected_and_missing_account_not_initialized(self):
        before = self.snapshot()
        for amount in (True, 0, -1, "0.001", "NaN", "Infinity"):
            with self.assertRaises(ValueError):
                self.submit(self.args("deposit", amount))
        for params in (self.args("dividend", 1), self.args("tax_adjust", 1, symbol="X"),
                       dict(self.args("deposit", 1), effective_date="2999-01-01"),
                       dict(self.args("deposit", 1), note=" ")):
            with self.assertRaises(ValueError):
                self.submit(params)
        for params in (self.args("withdraw", 101), self.args("tax_adjust", 101, symbol="600000")):
            self.assertEqual(self.submit(params)["reason"], "insufficient_cash")
        self.assertEqual(self.snapshot(), before)
        self.paths[2].unlink()
        with self.assertRaises(ValueError):
            self.submit(self.args("deposit", 1))
        self.assertFalse(self.paths[2].exists())

    def test_preexisting_difference_not_balanced_and_stage_failure_atomic(self):
        doc = json.loads(self.paths[2].read_bytes())
        doc["available_cash"] = 99.90
        self.paths[2].write_text(json.dumps(doc), encoding="utf-8")
        args = self.args("dividend", 1, symbol="600000")
        before = self.snapshot()
        with patch("real_ledger.write_json", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                self.submit(args)
        self.assertEqual(self.snapshot(), before)
        self.submit(args)
        triangle = reconcile(self.paths, self.lock)["checks"]["T1_triangle"]
        self.assertFalse(triangle["pass"])
        self.assertEqual(triangle["diff"], .10)