"""Calibration entry recovery checks; synthetic ledgers only."""
import tempfile
import unittest
from pathlib import Path

from filelock import FileLock
from ledger_guard import recovered_access
from ledger_recovery import RecoveryError, RecoveryStore
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class CalibrationRecoveryGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.judgments = self.root / "judgments.jsonl"
        self.before = b'{"source":"synthetic"}\n'
        self.judgments.write_bytes(self.before)
        self.store = RecoveryStore(self.root, {
            "paper_positions.json", "paper_trades.jsonl",
            "paper_account.json", "judgments.jsonl",
        })
        self.ns = {
            "J_FILE": self.judgments,
            "R_FILE": self.root / "results.jsonl",
            "FileLock": FileLock,
            "recovered_access": recovered_access,
        }
        functions_from(BASE / "calibration_monthly.py", ["main"], self.ns)

    def test_recovers_before_statistics(self):
        with FileLock(str(self.root / "guanlan.lock")):
            self.store.prepare({
                "judgments.jsonl": self.before + b'{"pending":true}\n'})
            self.store.apply_one("judgments.jsonl")
        entered = []

        def statistics_stub():
            self.assertEqual(self.judgments.read_bytes(), self.before)
            self.assertFalse((self.root / self.store.JOURNAL).exists())
            from filelock import Timeout
            with self.assertRaises(Timeout):
                with FileLock(str(self.root / "guanlan.lock"), timeout=0):
                    pass
            entered.append(True)

        self.ns["_main_locked"] = statistics_stub
        self.ns["main"]()
        self.assertEqual(entered, [True])

    def test_invalid_journal_blocks_statistics(self):
        journal = self.root / self.store.JOURNAL
        journal.write_bytes(b"{INVALID")
        entered = []
        self.ns["_main_locked"] = lambda: entered.append(True)
        with self.assertRaises(RecoveryError):
            self.ns["main"]()
        self.assertEqual(entered, [])
        self.assertEqual(journal.read_bytes(), b"{INVALID")
        self.assertEqual(self.judgments.read_bytes(), self.before)


if __name__ == "__main__":
    unittest.main()