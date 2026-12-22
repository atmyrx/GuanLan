"""Single accounting kernel contracts; synthetic numbers and source wiring only."""
import ast
import unittest
from pathlib import Path
from booking_core import buy_math, sell_math, cash_after

BASE = Path(__file__).resolve().parents[1]


class BookingCoreTests(unittest.TestCase):
    def test_new_buy_includes_fee_once(self):
        result = buy_math(10, 200, 5)
        self.assertEqual(result["cash_debit"], 2005)
        self.assertEqual(result["shares"], 200)
        self.assertEqual(result["cost"], 10.025)

    def test_increase_uses_existing_basis_and_increment_only(self):
        result = buy_math(
            11, 100, 5, current_cost=10.025, current_shares=200)
        self.assertEqual(result["cash_debit"], 1105)
        self.assertEqual(result["shares"], 300)
        self.assertEqual(result["cost"], 10.3667)

    def test_sale_cost_is_not_reduced_by_realized_profit(self):
        first = sell_math(12, 100, 6, cost=10.025)
        second = sell_math(11, 100, 5, cost=10.025)
        self.assertEqual(first["cash_credit"], 1194)
        self.assertEqual(first["pnl"], 191.5)
        self.assertEqual(second["pnl"], 92.5)
        self.assertEqual(
            cash_after(10000, cash_debit=2005,
                       cash_credit=first["cash_credit"] + second["cash_credit"]),
            10284)

    def test_actual_zero_and_net_loss_preserved(self):
        self.assertEqual(sell_math(12, 100, 0, cost=10.025)["pnl"], 197.5)
        result = sell_math(10.04, 100, 5, cost=10.025)
        self.assertEqual(result["pnl"], -3.5)
        self.assertLess(result["pnl_pct"], 0)

    def test_fees_are_supplied_not_estimated_in_kernel(self):
        self.assertEqual(buy_math(10, 100, 0)["cash_debit"], 1000)
        self.assertEqual(buy_math(10, 100, 8)["cash_debit"], 1008)
        # Arithmetic is not policy: callers retain cash-conflict decisions.
        self.assertEqual(cash_after(0, cash_debit=1000), -1000)

    def test_invalid_numbers_are_not_coerced_to_defaults(self):
        for function, arguments in (
                (buy_math, (True, 100, 5)),
                (buy_math, (10, 1.5, 5)),
                (buy_math, (10, 0, 5)),
                (buy_math, (float("nan"), 100, 5)),
                (buy_math, (10, 100, -1))):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    function(*arguments)
        with self.assertRaises(ValueError):
            sell_math(10, 100, 5, cost=0)
        with self.assertRaises(ValueError):
            buy_math(10, 100, 5, current_cost=None, current_shares=100)

    def test_sell_quantity_omission_is_explicit_and_oversell_never_clamped(self):
        from booking_core import sell_quantity
        self.assertEqual(sell_quantity(200, 100), 100)
        self.assertEqual(sell_quantity(200, None, allow_all=True), 200)
        for requested in (None, 0, -1, True, 1.5, 201):
            with self.subTest(requested=requested):
                with self.assertRaises(ValueError):
                    sell_quantity(200, requested)
        for held in (0, -1, True, 1.5):
            with self.subTest(held=held):
                with self.assertRaises(ValueError):
                    sell_quantity(held, 1)

    def test_partial_sale_preserves_cost_metadata_and_input(self):
        import copy
        from booking_core import position_after_sale
        original = {
            "symbol": "600000", "status": "active", "shares": 200,
            "cost": 10.025, "stop_loss": 9, "target": 12,
            "hwm": 13, "entry_reason": "synthetic",
            "custom": {"reference": "preserve"}}
        before = copy.deepcopy(original)
        remaining = position_after_sale(
            original, 100, closed_date="2026-11-02",
            sell_price=12, pnl=191.5)
        self.assertEqual(original, before)
        expected = copy.deepcopy(before)
        expected["shares"] = 100
        self.assertEqual(remaining, expected)
        remaining["custom"]["reference"] = "changed"
        self.assertEqual(original, before)

    def test_full_sale_preserves_historical_shares_and_rejects_oversell(self):
        from booking_core import position_after_sale
        original = {"symbol": "600000", "status": "active",
                    "shares": 100, "cost": 10.025}
        closed = position_after_sale(
            original, 100, closed_date="2026-11-02",
            sell_price=11, pnl=92.5)
        self.assertEqual(closed, dict(
            original, status="closed", closed="2026-11-02",
            sell_price=11, pnl=92.5))
        with self.assertRaises(ValueError):
            position_after_sale(
                original, 101, closed_date="2026-11-02",
                sell_price=11, pnl=92.5)
        with self.assertRaises(ValueError):
            position_after_sale(
                closed, 100, closed_date="2026-11-02",
                sell_price=11, pnl=92.5)

    def test_shared_plan_buy_increase_sell_without_mutating_inputs(self):
        import copy
        from booking_core import prepare_booking
        positions, trades = [], []
        account = {"total_capital": 10000, "available_cash": 10000,
                   "private_metadata": {"keep": True}}
        before = copy.deepcopy((positions, trades, account))
        seed = {"symbol": "600000", "name": "TEST", "status": "active",
                "entry_date": "2026-10-30", "stop_loss": 9, "target": 12,
                "custom": {"preserve": True}}
        common = dict(symbol="600000", booking_date="2026-11-02", event={})
        first = prepare_booking(
            positions, trades, account, side="buy", price=10, shares=200,
            total_fee=5, new_position=seed, **common)
        self.assertEqual((positions, trades, account), before)
        self.assertNotIn("shares", seed)
        self.assertEqual(first["account"]["available_cash"], 7995)
        second = prepare_booking(
            first["positions"], first["trades"], first["account"],
            side="buy", price=11, shares=100, total_fee=5,
            position=first["positions"][0], round_debit=True,
            risk_updates={"stop_loss": 9.5}, **common)
        self.assertEqual(second["position"]["shares"], 300)
        self.assertEqual(second["position"]["cost"], 10.3667)
        self.assertEqual(second["position"]["entry_date"], "2026-10-30")
        self.assertEqual(first["position"]["stop_loss"], 9)
        final = prepare_booking(
            second["positions"], second["trades"], second["account"],
            side="sell", price=12, shares=300, total_fee=6,
            position=second["positions"][0], **common)
        self.assertEqual(final["remaining_shares"], 0)
        self.assertEqual(final["position"]["status"], "closed")
        self.assertEqual(final["position"]["cost"], 10.3667)
        self.assertEqual(final["account"]["available_cash"], 10484)
        self.assertEqual(len(final["trades"]), 3)
        self.assertAlmostEqual(final["event"]["pnl"], 484.0)
        self.assertEqual(final["account"]["private_metadata"], {"keep": True})
        final["position"]["custom"]["preserve"] = False
        self.assertTrue(second["position"]["custom"]["preserve"])

    def test_shared_plan_cash_conflict_is_zero_mutation(self):
        import copy
        from booking_core import prepare_booking, BookingConflict
        positions, trades = [], []
        account = {"total_capital": 100, "available_cash": 100}
        before = copy.deepcopy((positions, trades, account))
        with self.assertRaises(BookingConflict) as caught:
            prepare_booking(
                positions, trades, account, side="buy", symbol="600000",
                price=10, shares=100, total_fee=5,
                booking_date="2026-11-02", event={}, require_cash=True,
                new_position={"symbol": "600000", "status": "active"})
        self.assertEqual(caught.exception.code, "cash_conflict")
        self.assertEqual((positions, trades, account), before)

    def test_shared_plan_preserves_legacy_zero_capital_cash_behavior(self):
        from booking_core import prepare_booking
        account = {"total_capital": 0, "available_cash": 7, "updated": "old"}
        plan = prepare_booking(
            [], [], account, side="buy", symbol="600000", price=10,
            shares=100, total_fee=5, booking_date="2026-11-02",
            event={"reason": "synthetic"}, maintain_cash=False,
            new_position={"symbol": "600000", "status": "active"})
        self.assertEqual(plan["account"], account)
        self.assertEqual(plan["event"]["cash_debit"], 1005)

    def test_old_and_new_entries_use_same_kernel(self):
        for filename, function, required in (
                ("main.py", "position_add", {"prepare_booking", "stage_booking"}),
                ("main.py", "position_increase", {"prepare_booking", "stage_booking", "buy_math"}),
                ("main.py", "position_close", {"prepare_booking", "stage_booking", "sell_quantity"}),
                ("confirmed_fill.py", "import_confirmed_fill",
                 {"prepare_booking", "stage_booking"})):
            with self.subTest(function=function):
                tree = ast.parse((BASE / filename).read_text(encoding="utf-8-sig"))
                node = next(n for n in tree.body
                            if isinstance(n, ast.FunctionDef) and n.name == function)
                calls = {
                    n.func.id if isinstance(n.func, ast.Name) else n.func.attr
                    for n in ast.walk(node) if isinstance(n, ast.Call)
                    and isinstance(n.func, (ast.Name, ast.Attribute))}
                self.assertTrue(required <= calls, required - calls)
                self.assertFalse(any(
                    isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "append" and isinstance(n.func.value, ast.Name)
                    and n.func.value.id in ("positions", "trades")
                    for n in ast.walk(node)),
                    "entry duplicated shared booking state transition")


if __name__ == "__main__":
    unittest.main()