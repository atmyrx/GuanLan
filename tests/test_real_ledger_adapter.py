"""Real transaction adapter contracts; temporary files only."""
import json
import tempfile
import unittest
from pathlib import Path
from filelock import FileLock
import real_ledger as real

class RealLedgerAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cash = self.root / "account.json"
        self.positions = self.root / "positions.json"
        self.paths = [self.cash, self.positions]
        self.cash.write_bytes(b'{"cash":1000}')
        self.positions.write_bytes(b'{"shares":0}')
        self.before = {p: p.read_bytes() for p in self.paths}
        self.lock = FileLock(str(self.root / "synthetic.lock"))

    def test_commit_and_staged_reads(self):
        with real.access(self.paths, self.lock):
            real.write_json(self.cash, {"cash": 900})
            real.write_json(self.positions, {"shares": 10})
            self.assertEqual(real.read_json(self.cash, None), {"cash": 900})
            self.assertEqual(self.cash.read_bytes(), self.before[self.cash])
        self.assertEqual(json.loads(self.cash.read_bytes()), {"cash": 900})
        self.assertEqual(json.loads(self.positions.read_bytes()), {"shares": 10})
        self.assertIsNone(real.current_batch())

    def test_business_exception_discards_every_staged_change(self):
        with self.assertRaises(RuntimeError):
            with real.access(self.paths, self.lock):
                real.write_json(self.cash, {"cash": 900})
                real.write_json(self.positions, {"shares": 10})
                raise RuntimeError("synthetic")
        for p, data in self.before.items():
            self.assertEqual(p.read_bytes(), data)
        self.assertIsNone(real.current_batch())
        self.assertFalse(self.lock.is_locked)

    def test_nested_access_reuses_batch_without_early_commit(self):
        with real.access(self.paths, self.lock) as outer:
            with real.access(self.paths, self.lock) as inner:
                self.assertIs(outer, inner)
                real.write_json(self.cash, {"cash": 900})
            self.assertEqual(self.cash.read_bytes(), self.before[self.cash])
        self.assertEqual(json.loads(self.cash.read_bytes()), {"cash": 900})

    def test_real_recovery_does_not_consume_paper_journal(self):
        paper = self.root / ".ledger-recovery.json"
        paper.write_bytes(b"synthetic paper sentinel")
        store = real.RealRecoveryStore(self.root, {p.name for p in self.paths})
        with self.lock:
            store.prepare({self.cash.name: b'{"cash":900}'})
            store.apply_one(self.cash.name)
        with real.access(self.paths, self.lock):
            self.assertEqual(real.read_json(self.cash, None), {"cash": 1000})
        self.assertEqual(paper.read_bytes(), b"synthetic paper sentinel")
        self.assertFalse((self.root / store.JOURNAL).exists())

    def test_stage_booking_requires_transaction_and_complete_writers(self):
        from unittest.mock import Mock
        plan = {"positions": [], "trades": [], "account": {"cash": 900}}
        writers = {key: Mock() for key in plan}
        with self.assertRaises(ValueError):
            real.stage_booking(plan, writers=writers)
        with real.access(self.paths, self.lock):
            with self.assertRaises(ValueError):
                real.stage_booking(plan, writers={"positions": writers["positions"]})
            invalid = dict(writers, account=None)
            with self.assertRaises(ValueError):
                real.stage_booking(plan, writers=invalid)
        for writer in writers.values():
            writer.assert_not_called()
        self.assertEqual({p: p.read_bytes() for p in self.paths}, self.before)

    def test_shared_staging_failure_discards_all_three_documents(self):
        trades = self.root / "trades.json"
        trades.write_text("[]", encoding="utf-8")
        paths = self.paths + [trades]
        before = {p: p.read_bytes() for p in paths}
        plan = {
            "positions": {"shares": 10}, "trades": [{"action": "synthetic"}],
            "account": {"cash": 900}}
        def fail_after_staging(value):
            real.write_json(trades, value)
            raise RuntimeError("synthetic second writer failure")
        with self.assertRaises(RuntimeError):
            with real.access(paths, self.lock):
                real.stage_booking(plan, writers={
                    "positions": lambda value: real.write_json(self.positions, value),
                    "trades": fail_after_staging,
                    "account": lambda value: real.write_json(self.cash, value)})
        self.assertEqual({p: p.read_bytes() for p in paths}, before)
        self.assertIsNone(real.current_batch())
        self.assertFalse(self.lock.is_locked)
        self.assertFalse((self.root / ".real-ledger-recovery.json").exists())

    def test_unguarded_read_and_write_rejected(self):
        with self.assertRaises(ValueError):
            real.read_json(self.cash, None)
        with self.assertRaises(ValueError):
            real.write_json(self.cash, {"cash": 0})
        self.assertEqual(self.cash.read_bytes(), self.before[self.cash])

if __name__ == "__main__":
    unittest.main()