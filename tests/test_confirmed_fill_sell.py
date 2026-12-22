"""Sell-import contracts using temporary ledgers, no main or network."""
import unittest
import test_confirmed_fill_transaction as fixture

class ConfirmedFillSell(unittest.TestCase):
    setUp = fixture.ConfirmedFillTransaction.setUp
    fill = fixture.ConfirmedFillTransaction.fill
    book = fixture.ConfirmedFillTransaction.book
    read = fixture.ConfirmedFillTransaction.read
    snapshot = fixture.ConfirmedFillTransaction.snapshot

    def seed_buy(self):
        result = self.book(self.fill(
            shares=200, executed_at="2026-10-30T09:35:00+08:00"))
        self.assertEqual(result["booking_status"], "booked")

    def sell(self, **changes):
        values = dict(side="sell", request_id="fixture.sell.1",
                      execution_id="sell-1", price="12",
                      shares=100, total_fee="6",
                      executed_at="2026-11-02T09:35:00+08:00")
        values.update(changes)
        return self.fill(**values)

    def test_partial_and_full_sale_reconcile_cash_cost_and_net_pnl(self):
        self.seed_buy()
        original_cost = self.read("positions")["positions"][0]["cost"]
        first = self.book(self.sell())
        self.assertEqual(first["booking_status"], "booked", first)
        self.assertEqual(first["cash_credit"], 1194)
        self.assertEqual(first["pnl"], 191.5)
        remaining = self.read("positions")["positions"][0]
        self.assertEqual(remaining["shares"], 100)
        self.assertEqual(remaining["cost"], original_cost)
        second = self.book(self.sell(
            request_id="fixture.sell.2", execution_id="sell-2",
            price="11", total_fee="5",
            executed_at="2026-11-02T09:36:00+08:00"))
        self.assertEqual(second["booking_status"], "booked", second)
        self.assertEqual(second["pnl"], 92.5)
        self.assertEqual(self.read("positions")["positions"][0]["status"], "closed")
        self.assertEqual(self.read("account")["available_cash"], 10284)
        sells = [t for t in self.read("trades") if t["action"] == "sell"]
        self.assertEqual(len(sells), 2)
        self.assertEqual(sum(t["pnl"] for t in sells), 284)
        self.assertTrue(all(t["hold_days"] == 3 for t in sells))

    def test_oversell_and_missing_position_are_zero_write(self):
        self.seed_buy()
        for changes in ({"shares": 201}, {"symbol": "600001"}):
            with self.subTest(changes=changes):
                before = self.snapshot()
                result = self.book(self.sell(**changes))
                self.assertEqual(result["booking_status"], "needs_reconciliation")
                self.assertEqual(result["reason_code"],
                                 "shares_conflict" if "shares" in changes
                                 else "position_missing")
                self.assertEqual(self.snapshot(), before)

    def test_sell_replays_do_not_sell_remaining_position(self):
        self.seed_buy()
        fill = self.sell()
        result = self.book(fill)
        self.assertEqual(result["booking_status"], "booked", result)
        before = self.snapshot()
        for rid in ("fixture.sell.1", "fixture.sell.replay"):
            replay = self.book(dict(fill, request_id=rid))
            self.assertIn(replay["booking_status"], ("booked", "duplicate"))
            self.assertEqual(self.snapshot(), before)

    def test_actual_zero_fee_is_not_replaced_by_estimated_commission(self):
        self.seed_buy()
        result = self.book(self.sell(total_fee="0"))
        self.assertEqual(result["booking_status"], "booked", result)
        self.assertEqual(result["cash_credit"], 1200)
        self.assertEqual(result["pnl"], 197.5)

    def test_gross_profit_can_be_net_loss(self):
        self.seed_buy()
        result = self.book(self.sell(price="10.04", total_fee="5"))
        self.assertEqual(result["booking_status"], "booked", result)
        self.assertEqual(result["pnl"], -3.5)
        trade = self.read("trades")[-1]
        self.assertEqual(trade["action"], "sell")
        self.assertEqual(trade["pnl"], -3.5)
        self.assertLess(trade["pnl_pct"], 0)

if __name__ == "__main__":
    unittest.main()