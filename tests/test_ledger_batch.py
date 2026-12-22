"""Staged file-set updates; temporary ledgers only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ledger_batch import LedgerBatch
from ledger_recovery import RecoveryStore


class LedgerBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.before = {
            "cash.json": b'{"cash":1000}',
            "positions.json": b'{"shares":0}',
            "trades.jsonl": b'{"action":"seed"}',
        }
        for name, data in self.before.items():
            (self.root / name).write_bytes(data)
        self.store = RecoveryStore(self.root, set(self.before))
        self.store.recover()
        self.batch = LedgerBatch(self.store)

    def assert_original(self):
        for name, data in self.before.items():
            self.assertEqual((self.root / name).read_bytes(), data)
        self.assertFalse((self.root / self.store.JOURNAL).exists())

    def stage_trade(self):
        self.batch.stage_json("cash.json", {"cash": 900})
        self.batch.stage_json("positions.json", {"shares": 10})

    def test_staging_changes_memory_only(self):
        self.stage_trade()
        self.assertEqual(
            json.loads(self.batch.read_bytes("cash.json")), {"cash": 900})
        self.assert_original()
        self.batch.discard()
        self.assert_original()

    def test_successful_batch_commits_all_targets(self):
        self.stage_trade()
        self.assertEqual(self.batch.commit(), "committed")
        for name, expected in (
                ("cash.json", {"cash": 900}),
                ("positions.json", {"shares": 10})):
            self.assertEqual(
                json.loads((self.root / name).read_bytes()), expected)
        self.assertFalse((self.root / self.store.JOURNAL).exists())

    def test_second_apply_failure_restores_all_originals(self):
        self.stage_trade()
        original_apply = self.store.apply_one
        calls = []

        def fail_second(name):
            calls.append(name)
            if len(calls) == 2:
                raise OSError("synthetic second apply failure")
            return original_apply(name)

        with patch.object(self.store, "apply_one", side_effect=fail_second):
            with self.assertRaises(OSError):
                self.batch.commit()
        self.assertEqual(len(calls), 2)
        self.assert_original()

    def test_failure_before_commit_marker_restores_originals(self):
        self.stage_trade()
        with patch.object(
                self.store, "commit",
                side_effect=OSError("synthetic pre-marker failure")):
            with self.assertRaises(OSError):
                self.batch.commit()
        self.assert_original()

    def test_jsonl_append_preserves_original_and_staged_rows(self):
        self.batch.append_jsonl("trades.jsonl", {"action": "buy"})
        self.batch.append_jsonl("trades.jsonl", {"action": "sell"})
        self.assert_original()
        self.batch.commit()
        rows = [
            json.loads(line)
            for line in (self.root / "trades.jsonl").read_bytes().splitlines()
        ]
        self.assertEqual(rows, [
            {"action": "seed"}, {"action": "buy"}, {"action": "sell"}])

    def test_invalid_serialization_does_not_replace_staged_value(self):
        self.batch.stage_json("cash.json", {"cash": 900})
        staged = self.batch.read_bytes("cash.json")
        with self.assertRaises(ValueError):
            self.batch.stage_json("cash.json", {"cash": float("nan")})
        self.assertEqual(self.batch.read_bytes("cash.json"), staged)
        self.batch.discard()
        self.assert_original()


    def assert_committed_targets(self):
        for name, expected in (
                ("cash.json", {"cash": 900}),
                ("positions.json", {"shares": 10})):
            self.assertEqual(
                json.loads((self.root / name).read_bytes()), expected)

    def test_exception_after_commit_marker_reports_committed(self):
        from ledger_batch import CommittedOutcomeError
        self.stage_trade()
        original_commit = self.store.commit

        def commit_then_fail():
            original_commit()
            raise OSError("synthetic post-marker failure")

        with patch.object(self.store, "commit", side_effect=commit_then_fail):
            with self.assertRaises(CommittedOutcomeError):
                self.batch.commit()
        self.assert_committed_targets()
        self.assertFalse((self.root / self.store.JOURNAL).exists())
        with self.assertRaises(ValueError):
            self.batch.commit()

    def test_cleanup_failure_reports_committed_and_retains_journal(self):
        from ledger_batch import CommittedOutcomeError
        self.stage_trade()
        with patch.object(
                self.store, "recover",
                side_effect=OSError("synthetic cleanup failure")):
            with self.assertRaises(CommittedOutcomeError):
                self.batch.commit()
        self.assert_committed_targets()
        self.assertTrue((self.root / self.store.JOURNAL).exists())
        self.assertEqual(self.store.recover(), "committed")
        self.assert_committed_targets()
        self.assertFalse((self.root / self.store.JOURNAL).exists())


if __name__ == "__main__":
    unittest.main()