"""Proposed importer contracts. Temporary ledgers only; no main or network."""
import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from filelock import FileLock
from confirmed_fill import import_confirmed_fill

NOW = datetime(2026, 11, 2, 10, tzinfo=timezone(timedelta(hours=8)))


class ConfirmedFillTransaction(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths = {
            name: self.root / (name + ".json")
            for name in ("account", "positions", "trades")}
        for name, value in (
                ("account", {"total_capital": 10000, "available_cash": 10000}),
                ("positions", {"positions": []}), ("trades", [])):
            self.paths[name].write_text(json.dumps(value), encoding="utf-8")
        self.lock = FileLock(str(self.root / "fixture.lock"))

    def fill(self, **changes):
        value = {
            "request_id": "fixture.tx.1", "account_alias": "test-account",
            "execution_id": "execution-1", "symbol": "600000", "side": "buy",
            "executed_at": "2026-11-02T09:35:00+08:00",
            "price": "10", "shares": 100,
            "fee_mode": "actual", "total_fee": "5",
            "evidence_type": "manual_confirmation",
            "evidence_ref": "synthetic-reference"}
        value.update(changes)
        return value

    def book(self, fill):
        return import_confirmed_fill(
            fill, paths=self.paths, lock=self.lock,
            account_alias="test-account", now=NOW)

    def read(self, name):
        return json.loads(self.paths[name].read_text(encoding="utf-8"))

    def snapshot(self):
        return {name: path.read_bytes() for name, path in self.paths.items()}

    def test_actual_fee_buy_and_unknown_policy_are_explicit(self):
        result = self.book(self.fill())
        self.assertEqual(result["booking_status"], "booked", result)
        self.assertEqual(result["policy_status"], "UNKNOWN", result)
        self.assertEqual(self.read("account")["available_cash"], 8995)
        position = self.read("positions")["positions"][0]
        self.assertEqual(position["shares"], 100)
        self.assertEqual(position["cost"], 10.05)
        self.assertIsNone(position["stop_loss"])
        self.assertEqual(len(self.read("trades")), 1)

    def test_same_request_and_cross_request_replay_do_not_book_again(self):
        fill = self.fill()
        self.book(fill)
        before = self.snapshot()
        for request_id in ("fixture.tx.1", "fixture.tx.2"):
            result = self.book(dict(fill, request_id=request_id))
            self.assertIn(result["booking_status"], ("booked", "duplicate"))
            self.assertEqual(self.snapshot(), before)

    def test_same_execution_changed_amount_conflicts_without_writes(self):
        self.book(self.fill())
        before = self.snapshot()
        result = self.book(self.fill(request_id="fixture.tx.2", price="11"))
        self.assertEqual(result["booking_status"], "needs_reconciliation")
        self.assertEqual(self.snapshot(), before)

    def test_same_request_different_execution_conflicts_without_writes(self):
        self.book(self.fill())
        before = self.snapshot()
        result = self.book(self.fill(execution_id="execution-2"))
        self.assertEqual(result["booking_status"], "needs_reconciliation")
        self.assertEqual(self.snapshot(), before)

    def test_insufficient_cash_and_wrong_account_preserve_all_bytes(self):
        for changes in ({"price": "200"}, {"account_alias": "another-account"}):
            with self.subTest(changes=changes):
                before = self.snapshot()
                result = self.book(self.fill(**changes))
                self.assertEqual(result["booking_status"], "needs_reconciliation")
                self.assertEqual(self.snapshot(), before)

    def test_distinct_same_price_quantity_fills_are_both_recorded(self):
        self.book(self.fill())
        result = self.book(self.fill(
            request_id="fixture.tx.2", execution_id="execution-2",
            executed_at="2026-11-02T09:36:00+08:00"))
        self.assertEqual(result["booking_status"], "booked")
        self.assertEqual(self.read("account")["available_cash"], 7990)
        self.assertEqual(self.read("positions")["positions"][0]["shares"], 200)
        self.assertEqual(len(self.read("trades")), 2)


    def test_second_staging_failure_preserves_all_ledger_bytes(self):
        from unittest.mock import patch
        import real_ledger as ledger
        original = ledger.write_json
        calls = []

        def fail_second(path, value):
            calls.append(path)
            if len(calls) == 2:
                raise RuntimeError("synthetic staging failure")
            return original(path, value)

        before = self.snapshot()
        with patch.object(ledger, "write_json", side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                self.book(self.fill())
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(ledger.current_batch())
        self.assertFalse(self.lock.is_locked)
        self.assertFalse((self.root / ".real-ledger-recovery.json").exists())
        self.assertEqual(self.book(self.fill())["booking_status"], "booked")

    def test_historical_insert_preserves_all_bytes(self):
        self.book(self.fill(executed_at="2026-11-02T09:40:00+08:00"))
        before = self.snapshot()
        result = self.book(self.fill(
            request_id="fixture.tx.2", execution_id="execution-2",
            executed_at="2026-11-02T09:35:00+08:00"))
        self.assertEqual(result["booking_status"], "needs_reconciliation")
        self.assertEqual(result["reason_code"], "historical_insert_requires_review")
        self.assertEqual(self.snapshot(), before)

    def test_sell_without_position_is_explicit_and_zero_write(self):
        before = self.snapshot()
        result = self.book(self.fill(side="sell"))
        self.assertEqual(result["booking_status"], "needs_reconciliation")
        self.assertEqual(result["reason_code"], "position_missing")
        self.assertEqual(self.snapshot(), before)

    def test_increase_preserves_existing_risk_and_entry_metadata(self):
        self.book(self.fill())
        document = self.read("positions")
        position = document["positions"][0]
        position.update(stop_loss=9, target=12, hwm=11,
                        entry_reason="synthetic original reason")
        self.paths["positions"].write_text(
            json.dumps(document), encoding="utf-8")
        preserved = {key: copy.deepcopy(position[key]) for key in (
            "stop_loss", "target", "hwm", "entry_date", "added", "entry_reason")}
        result = self.book(self.fill(
            request_id="fixture.tx.2", execution_id="execution-2",
            executed_at="2026-11-02T09:36:00+08:00"))
        self.assertEqual(result["booking_status"], "booked")
        actual = self.read("positions")["positions"][0]
        self.assertEqual(actual["shares"], 200)
        self.assertEqual({key: actual[key] for key in preserved}, preserved)


if __name__ == "__main__":
    unittest.main()