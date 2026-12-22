"""Harvester entry recovery tests; no diary scanning or production IO."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filelock import FileLock
from ledger_recovery import RecoveryError, RecoveryStore

BASE = Path(__file__).resolve().parents[1]


class HarvestRecoveryGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        spec = importlib.util.spec_from_file_location(
            "harvest_recovery_fixture", BASE / "harvest_judgments.py")
        self.harvest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.harvest)
        self.harvest.J_FILE = self.root / "judgments.jsonl"
        self.harvest.DATA_LOCK = FileLock(str(self.root / "guanlan.lock"))
        self.before = b'{"source":"synthetic"}\n'
        self.harvest.J_FILE.write_bytes(self.before)
        self.allowed = {
            "paper_positions.json", "paper_trades.jsonl",
            "paper_account.json", "judgments.jsonl",
        }
        self.store = RecoveryStore(self.root, self.allowed)

    def test_entry_recovers_before_scanning_under_lock(self):
        with self.harvest.DATA_LOCK:
            self.store.prepare({
                "judgments.jsonl": self.before + b'{"source":"pending"}\n'})
            self.store.apply_one("judgments.jsonl")
        observed = []

        def scan_stub():
            observed.append(self.harvest.DATA_LOCK.is_locked)
            self.assertEqual(self.harvest.J_FILE.read_bytes(), self.before)
            self.assertFalse((self.root / self.store.JOURNAL).exists())

        with patch.object(self.harvest, "_main_locked", side_effect=scan_stub):
            self.harvest.main()
        self.assertEqual(observed, [True])
        self.assertFalse(self.harvest.DATA_LOCK.is_locked)

    def test_invalid_journal_prevents_scan(self):
        journal = self.root / self.store.JOURNAL
        journal.write_bytes(b"{INVALID")
        with patch.object(self.harvest, "_main_locked") as scan:
            with self.assertRaises(RecoveryError):
                self.harvest.main()
            scan.assert_not_called()
        self.assertEqual(journal.read_bytes(), b"{INVALID")
        self.assertEqual(self.harvest.J_FILE.read_bytes(), self.before)
        self.assertFalse(self.harvest.DATA_LOCK.is_locked)


if __name__ == "__main__":
    unittest.main()