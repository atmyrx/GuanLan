"""Settlement entry guard contracts; synthetic ledgers only."""
import tempfile
import unittest
from pathlib import Path

from filelock import FileLock
from ledger_guard import recovered_access
from ledger_recovery import RecoveryError, RecoveryStore
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class SettlementRecoveryGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.judgments = self.root / "judgments.jsonl"
        self.results = self.root / "results.jsonl"
        self.before = b'{"source":"synthetic"}\n'
        self.judgments.write_bytes(self.before)
        self.allowed = {
            "paper_positions.json", "paper_trades.jsonl",
            "paper_account.json", self.judgments.name,
        }
        self.store = RecoveryStore(self.root, self.allowed)
        self.ns = {
            "J_FILE": self.judgments, "R_FILE": self.results,
            "FileLock": FileLock, "recovered_access": recovered_access,
        }
        functions_from(BASE / "settle_results.py", ["main"], self.ns)

    def test_recovers_before_settlement_and_holds_shared_lock(self):
        lock_path = self.root / "guanlan.lock"
        with FileLock(str(lock_path)):
            self.store.prepare({
                self.judgments.name: self.before + b'{"pending":true}\n'})
            self.store.apply_one(self.judgments.name)
        entered = []

        def settle_stub():
            self.assertEqual(self.judgments.read_bytes(), self.before)
            self.assertFalse((self.root / self.store.JOURNAL).exists())
            # A separate lock instance must not acquire the held file lock.
            from filelock import Timeout
            competing = FileLock(str(lock_path), timeout=0)
            with self.assertRaises(Timeout):
                with competing:
                    pass
            entered.append(True)

        self.ns["_main_locked"] = settle_stub
        self.ns["main"]()
        self.assertEqual(entered, [True])
        self.assertFalse(self.results.exists())

    def test_invalid_journal_blocks_settlement(self):
        journal = self.root / self.store.JOURNAL
        journal.write_bytes(b"{INVALID")
        entered = []
        self.ns["_main_locked"] = lambda: entered.append(True)
        with self.assertRaises(RecoveryError):
            self.ns["main"]()
        self.assertEqual(entered, [])
        self.assertEqual(journal.read_bytes(), b"{INVALID")
        self.assertEqual(self.judgments.read_bytes(), self.before)
        self.assertFalse(self.results.exists())

    def test_different_result_directory_rejected_before_business(self):
        self.ns["R_FILE"] = self.root / "other" / "results.jsonl"
        entered = []
        self.ns["_main_locked"] = lambda: entered.append(True)
        with self.assertRaises(ValueError):
            self.ns["main"]()
        self.assertEqual(entered, [])
        self.assertFalse((self.root / "other").exists())


if __name__ == "__main__":
    unittest.main()