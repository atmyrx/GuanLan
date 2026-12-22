"""Sell-specific importer process tests; all files are temporary fixtures."""
import json
import sys
import unittest
import test_confirmed_fill_process as fixture

class ConfirmedFillSellProcess(unittest.TestCase):
    run_child = fixture.ConfirmedFillProcess.run_child
    snapshot = fixture.ConfirmedFillProcess.snapshot
    pair = fixture.ConfirmedFillProcess.pair
    test_same_execution_different_requests_concurrently_books_once = (
        fixture.ConfirmedFillProcess.
        test_same_execution_different_requests_concurrently_books_once)
    test_distinct_concurrent_fills_preserve_both_cash_updates = (
        fixture.ConfirmedFillProcess.
        test_distinct_concurrent_fills_preserve_both_cash_updates)
    test_partial_process_exit_recovers_then_retry_books_once = (
        fixture.ConfirmedFillProcess.
        test_partial_process_exit_recovers_then_retry_books_once)
    test_committed_response_loss_replay_does_not_book_twice = (
        fixture.ConfirmedFillProcess.
        test_committed_response_loss_replay_does_not_book_twice)

    def setUp(self):
        fixture.ConfirmedFillProcess.setUp(self)
        (self.root / "positions.json").write_text(json.dumps({
            "positions": [{
                "symbol": "600000", "name": "SYNTHETIC",
                "status": "active", "shares": 300, "cost": 10,
                "entry_date": "2026-10-30", "stop_loss": 9, "target": 12}]
        }), encoding="utf-8")

    def command(self, mode, rid="fixture.1", eid="execution.1", worker="0"):
        anchor = '"symbol": "600000", "side": "buy"'
        self.assertEqual(fixture.CHILD.count(anchor), 1)
        source = fixture.CHILD.replace(
            anchor, '"symbol": "600000", "side": "sell"', 1)
        return [sys.executable, "-B", "-c", source, str(fixture.BASE),
                str(self.root), mode, rid, eid, worker]

    def assert_bookings(self, count):
        account = json.loads((self.root / "account.json").read_bytes())
        positions = json.loads(
            (self.root / "positions.json").read_bytes())["positions"]
        trades = json.loads((self.root / "trades.json").read_bytes())
        self.assertEqual(account["available_cash"], 10000 + count * 995)
        self.assertEqual(len(account["_confirmed_fills_v1"]), count)
        self.assertEqual(len(trades), count)
        self.assertTrue(all(t["action"] == "sell" for t in trades))
        self.assertEqual(sum(t["pnl"] for t in trades), -5 * count)
        position = positions[0]
        self.assertEqual(position["shares"], 300 - count * 100)
        self.assertEqual(position["cost"], 10)
        self.assertEqual(position["status"], "active")
        self.assertEqual(position["stop_loss"], 9)
        self.assertEqual(position["target"], 12)
        self.assertFalse(
            (self.root / ".real-ledger-recovery.json").exists())

if __name__ == "__main__":
    unittest.main()