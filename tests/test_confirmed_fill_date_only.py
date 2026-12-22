"""Date-only manual receipts: synthetic fixtures, never production ledgers."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from filelock import FileLock
from confirmed_fill import import_confirmed_fill


class DateOnlyManualFills(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.paths = {k: root / f"{k}.json" for k in ("account", "positions", "trades")}
        self.lock = FileLock(str(root / "ledger.lock"))
        self.now = datetime.fromisoformat("2026-11-27T16:04:15+08:00")
        self.write("account", {"available_cash": 12352.83, "total_capital": 14201.77})
        self.write("positions", {"positions": []})
        self.write("trades", [{"symbol": "603816", "date": "2026-11-27",
                               "action": "sell", "shares": 100, "price": 25.38}])

    def write(self, key, value):
        self.paths[key].write_text(json.dumps(value), encoding="utf-8")

    def read(self, key):
        return json.loads(self.paths[key].read_text(encoding="utf-8"))

    def book(self, symbol="601298", request_id="fixture.port", price="10.01", shares=200,
             side="buy"):
        return import_confirmed_fill(
            {"request_id": request_id, "account_alias": "fixture",
             "symbol": symbol, "side": side, "trade_date": "2026-11-27",
             "price": price, "shares": shares, "fee_mode": "estimated",
             "evidence_type": "manual_confirmation", "evidence_ref": "synthetic confirmation"},
            paths=self.paths, lock=self.lock, account_alias="fixture", now=self.now,
            fee_estimator=lambda symbol, price, shares, side:
                {"total_fee": {"601298": "5.02", "600600": "5.06"}.get(symbol, "6.29")})

    def test_independent_buys_book_without_fabricating_time_or_actual_fee(self):
        self.assertEqual(self.book()["booking_status"], "booked")
        self.assertEqual(self.book("600600", "fixture.beer", "55.15", 100)["booking_status"],
                         "booked")
        self.assertEqual(self.read("account")["available_cash"], 4825.75)
        self.assertEqual({p["symbol"]: p["shares"] for p in self.read("positions")["positions"]},
                         {"601298": 200, "600600": 100})
        trades = self.read("trades")
        self.assertEqual(len(trades), 3)
        for row, fee in zip(trades[1:], (5.02, 5.06)):
            self.assertIsNone(row.get("executed_at"))
            self.assertNotIn("fees_actual_total", row)
            self.assertEqual(row["fee_mode"], "estimated")
            self.assertEqual(row["fees_estimated_total"], fee)
        before = {k: p.read_bytes() for k, p in self.paths.items()}
        self.assertIn(self.book()["booking_status"], ("booked", "duplicate"))
        self.assertEqual(before, {k: p.read_bytes() for k, p in self.paths.items()})

    def test_different_confirmation_same_facts_is_not_a_second_fill_by_default(self):
        self.assertEqual(self.book()["booking_status"], "booked")
        result = self.book(request_id="fixture.possible-duplicate")
        self.assertEqual(result["booking_status"], "needs_reconciliation")
        self.assertEqual(result["reason_code"], "possible_duplicate_existing_entry")
        self.assertEqual(len(self.read("trades")), 2)

    def test_same_day_opposite_side_needs_order_review(self):
        result = self.book("603816", "fixture.reopen", "25.00", 100)
        self.assertEqual(result["booking_status"], "needs_reconciliation")
        self.assertEqual(result["reason_code"], "history_order_unknown")
        self.assertEqual(len(self.read("trades")), 1)

    def test_buy_cannot_assume_same_day_sale_funded_it(self):
        self.write("account", {"available_cash": 2500, "total_capital": 14201.77})
        result = self.book()
        self.assertEqual(result["booking_status"], "needs_reconciliation")
        self.assertEqual(len(self.read("trades")), 1)
        self.assertEqual(self.read("account")["available_cash"], 2500)


if __name__ == "__main__":
    unittest.main()