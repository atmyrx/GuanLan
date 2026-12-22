"""Recovery-before-access contracts; temporary ledgers and lock only."""
import tempfile
import unittest
from pathlib import Path

from filelock import FileLock
from ledger_guard import recovered_access
from ledger_recovery import RecoveryError, RecoveryStore


class LedgerGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.allowed = {"cash.json"}
        self.target = self.root / "cash.json"
        self.before = b'{"cash":1000}'
        self.target.write_bytes(self.before)
        self.lock = FileLock(str(self.root / "synthetic.lock"))
        self.store = RecoveryStore(self.root, self.allowed)

    def test_recovers_before_business_and_holds_lock(self):
        with self.lock:
            self.store.prepare({"cash.json": b'{"cash":900}'})
            self.store.apply_one("cash.json")
        with recovered_access(self.root, self.allowed, self.lock) as store:
            self.assertTrue(self.lock.is_locked)
            self.assertEqual(self.target.read_bytes(), self.before)
            self.assertFalse((self.root / store.JOURNAL).exists())
        self.assertFalse(self.lock.is_locked)

    def test_invalid_journal_blocks_business_and_releases_lock(self):
        journal = self.root / self.store.JOURNAL
        journal.write_bytes(b"{INVALID")
        entered = []
        with self.assertRaises(RecoveryError):
            with recovered_access(self.root, self.allowed, self.lock):
                entered.append(True)
        self.assertEqual(entered, [])
        self.assertFalse(self.lock.is_locked)
        self.assertEqual(journal.read_bytes(), b"{INVALID")
        self.assertEqual(self.target.read_bytes(), self.before)

    def test_business_exception_propagates_and_releases_lock(self):
        with self.assertRaisesRegex(RuntimeError, "synthetic business failure"):
            with recovered_access(self.root, self.allowed, self.lock):
                self.assertTrue(self.lock.is_locked)
                raise RuntimeError("synthetic business failure")
        self.assertFalse(self.lock.is_locked)
        self.assertEqual(self.target.read_bytes(), self.before)


if __name__ == "__main__":
    unittest.main()