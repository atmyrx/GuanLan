"""Receipt and booking must commit together; synthetic transaction only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from filelock import FileLock
import real_ledger as real
import request_receipts as receipts

class ReceiptTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.account = self.root / "account.json"
        self.positions = self.root / "positions.json"
        self.paths = [self.account, self.positions]
        self.account.write_text(json.dumps({"available_cash": 10000}),
                                encoding="utf-8")
        self.positions.write_text(json.dumps({"shares": 0}), encoding="utf-8")
        self.lock = FileLock(str(self.root / "synthetic.lock"))
        self.executions = 0

    def book(self, request_id, shares=100):
        digest = receipts.fingerprint(
            "synthetic_buy", {"symbol": "600000", "shares": shares})
        with real.access(self.paths, self.lock):
            account = real.read_json(self.account, None)
            previous = receipts.lookup(account, request_id, digest)
            if previous is not None:
                return previous
            self.executions += 1
            positions = real.read_json(self.positions, None)
            account["available_cash"] -= shares * 10
            positions["shares"] += shares
            result = {"status": "added", "shares": shares}
            account = receipts.record(account, request_id, digest, result)
            real.write_json(self.account, account)
            real.write_json(self.positions, positions)
            return result

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.paths}

    def test_replay_does_not_run_booking_again(self):
        first = self.book("fixture:buy:1")
        committed = self.snapshot()
        self.assertEqual(self.book("fixture:buy:1"), first)
        self.assertEqual(self.executions, 1)
        self.assertEqual(self.snapshot(), committed)
        account = json.loads(self.account.read_bytes())
        self.assertEqual(account["available_cash"], 9000)
        self.assertEqual(len(account[receipts.FIELD]), 1)

    def test_conflicting_request_id_does_not_modify_ledgers(self):
        self.book("fixture:buy:1")
        committed = self.snapshot()
        with self.assertRaises(receipts.ReceiptError):
            self.book("fixture:buy:1", shares=200)
        self.assertEqual(self.executions, 1)
        self.assertEqual(self.snapshot(), committed)

    def test_failed_commit_rolls_back_receipt_and_booking_then_retry(self):
        before = self.snapshot()
        original = real.RealRecoveryStore.apply_one
        calls = []

        def fail_second(store, name):
            calls.append(name)
            if len(calls) == 2:
                raise OSError("synthetic apply failure")
            return original(store, name)

        with patch.object(real.RealRecoveryStore, "apply_one", fail_second):
            with self.assertRaises(OSError):
                self.book("fixture:buy:1")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(
            (self.root / real.RealRecoveryStore.JOURNAL).exists())
        self.assertNotIn(
            receipts.FIELD, json.loads(self.account.read_bytes()))
        self.book("fixture:buy:1")
        committed = self.snapshot()
        self.book("fixture:buy:1")
        self.assertEqual(self.snapshot(), committed)
        self.assertEqual(self.executions, 2)
        self.assertEqual(
            json.loads(self.positions.read_bytes())["shares"], 100)

if __name__ == "__main__":
    unittest.main()