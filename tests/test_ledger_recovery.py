"""Recovery protocol contracts; all paths are synthetic temporary files.

ledger_recovery is intentionally implemented after these contracts.
Its caller must hold the common lock across recovery and the operation.
"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


class LedgerRecoveryTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "ledger_recovery_under_test", BASE / "ledger_recovery.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cash = self.root / "cash.json"
        self.positions = self.root / "positions.json"
        self.cash.write_bytes(b'{"cash":1000}')
        self.positions.write_bytes(b'{"shares":0}')
        self.before = {
            self.cash.name: self.cash.read_bytes(),
            self.positions.name: self.positions.read_bytes(),
        }
        self.after = {
            self.cash.name: b'{"cash":900}',
            self.positions.name: b'{"shares":10}',
        }
        self.store = self.module.RecoveryStore(
            self.root, allowed_names=set(self.before))

    def assert_state(self, expected):
        for name, data in expected.items():
            self.assertEqual((self.root / name).read_bytes(), data)

    def test_uncommitted_partial_apply_restores_before(self):
        self.store.prepare(self.after)
        self.store.apply_one(self.cash.name)
        self.store.recover()
        self.assert_state(self.before)

    def test_committed_apply_preserves_after(self):
        self.store.prepare(self.after)
        for name in self.after:
            self.store.apply_one(name)
        self.store.commit()
        self.store.recover()
        self.assert_state(self.after)

    def test_repeated_recovery_is_idempotent(self):
        self.store.prepare(self.after)
        self.store.apply_one(self.positions.name)
        self.store.recover()
        self.store.recover()
        self.assert_state(self.before)

    def test_external_change_blocks_recovery_without_overwrite(self):
        self.store.prepare(self.after)
        self.store.apply_one(self.cash.name)
        external = b'{"shares":999}'
        self.positions.write_bytes(external)
        with self.assertRaises(self.module.RecoveryError):
            self.store.recover()
        self.assertEqual(self.positions.read_bytes(), external)
        # Validate all targets before changing any of them.
        self.assertEqual(self.cash.read_bytes(), self.after[self.cash.name])

    def test_path_outside_allowlist_is_rejected_before_writes(self):
        with self.assertRaises(self.module.RecoveryError):
            self.store.prepare({"../outside.json": b"{}"})
        self.assert_state(self.before)


    def test_created_file_is_removed_on_rollback(self):
        self.positions.unlink()
        self.store.prepare(self.after)
        self.store.apply_one(self.positions.name)
        self.assertTrue(self.positions.exists())
        self.store.recover()
        self.assertFalse(self.positions.exists())
        self.assertEqual(self.cash.read_bytes(), self.before[self.cash.name])

    def test_incomplete_transaction_cannot_commit(self):
        self.store.prepare(self.after)
        self.store.apply_one(self.cash.name)
        with self.assertRaises(self.module.RecoveryError):
            self.store.commit()
        self.assertTrue((self.root / self.store.JOURNAL).exists())
        self.store.recover()
        self.assert_state(self.before)

    def test_corrupt_journal_blocks_recovery_and_preserves_files(self):
        self.store.prepare(self.after)
        self.store.apply_one(self.cash.name)
        journal = self.root / self.store.JOURNAL
        journal.write_bytes(b"{INVALID")
        current = {name: (self.root / name).read_bytes()
                   for name in self.before}
        with self.assertRaises(self.module.RecoveryError):
            self.store.recover()
        self.assert_state(current)
        self.assertEqual(journal.read_bytes(), b"{INVALID")

    def test_pending_journal_blocks_new_transaction(self):
        self.store.prepare(self.after)
        journal = self.root / self.store.JOURNAL
        original = journal.read_bytes()
        with self.assertRaises(self.module.RecoveryError):
            self.store.prepare(self.after)
        self.assertEqual(journal.read_bytes(), original)
        self.assert_state(self.before)


if __name__ == "__main__":
    unittest.main()