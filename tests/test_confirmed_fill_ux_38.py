"""#38(修订) isolated regression tests: import_fill optional name/stop_loss/target & stop_loss_unset substate."""
import unittest
from confirmed_fill import (
    FillValidationError, economic_digest, import_confirmed_fill,
    normalize_dated_manual_fill, normalize_fill)
from fill_policy import assess_policy
import test_confirmed_fill_transaction as fixture


class ConfirmedFillUx38Tests(unittest.TestCase):
    setUp = fixture.ConfirmedFillTransaction.setUp
    fill = fixture.ConfirmedFillTransaction.fill
    read = fixture.ConfirmedFillTransaction.read

    def test_optional_name_stop_target_do_not_change_economic_digest(self):
        base = normalize_fill(self.fill(), now=fixture.NOW)
        enriched = normalize_fill(
            self.fill(name="青岛港", stop_loss="9.5", target="11.2"),
            now=fixture.NOW)
        self.assertEqual(enriched["name"], "青岛港")
        self.assertEqual(enriched["stop_loss"], "9.5")
        self.assertEqual(enriched["target"], "11.2")
        self.assertEqual(economic_digest(base), economic_digest(enriched))

    def test_invalid_optional_risk_or_name_rejected(self):
        for bad in ({"stop_loss": 0}, {"stop_loss": -1}, {"target": "nan"},
                    {"name": "   "}, {"name": "A" * 65}):
            with self.subTest(bad=bad):
                with self.assertRaises(FillValidationError):
                    normalize_fill(self.fill(**bad), now=fixture.NOW)

    def test_buy_persists_name_stop_target_on_position_and_trade_and_passes_gate(self):
        seen_stops = []

        def stub_assessor(fill, ledger_view):
            seen_stops.append(fill.get("stop_loss"))
            return None  # gate passed

        res = import_confirmed_fill(
            self.fill(name="青岛港", stop_loss=9.5, target=11.0),
            paths=self.paths, lock=self.lock,
            account_alias="test-account", now=fixture.NOW,
            assessor=stub_assessor)
        self.assertEqual(res["booking_status"], "booked")
        self.assertEqual(res["policy_status"], "PASS")
        self.assertEqual(res["policy_assessment"]["policy_substate"], "checked_pass")
        self.assertFalse(res["policy_assessment"]["needs_exit_plan"])
        self.assertEqual(seen_stops, ["9.5"])

        pos = self.read("positions")["positions"][0]
        trade = self.read("trades")[0]
        self.assertEqual(pos["name"], "青岛港")
        self.assertEqual(pos["stop_loss"], 9.5)
        self.assertEqual(pos["target"], 11.0)
        self.assertEqual(trade["name"], "青岛港")

    def test_dated_manual_buy_backfills_name_on_existing_code_only_position(self):
        first = {
            "request_id": "fx.dated.1", "account_alias": "test-account",
            "symbol": "601298", "side": "buy", "trade_date": "2026-10-30",
            "price": "10.00", "shares": 100, "fee_mode": "estimated",
            "evidence_type": "manual_confirmation", "evidence_ref": "initial buy",
        }
        fee_est = lambda sym, price, shares, side: {"total_fee": "5.00"}
        r1 = import_confirmed_fill(
            first, paths=self.paths, lock=self.lock,
            account_alias="test-account", now=fixture.NOW,
            assessor=None, fee_estimator=fee_est)
        self.assertEqual(r1["booking_status"], "booked")
        self.assertEqual(self.read("positions")["positions"][0]["name"], "601298")

        second = {
            "request_id": "fx.dated.2", "account_alias": "test-account",
            "symbol": "601298", "side": "buy", "trade_date": "2026-11-02",
            "price": "10.20", "shares": 100, "fee_mode": "estimated",
            "evidence_type": "manual_confirmation", "evidence_ref": "add buy",
            "name": "青岛港", "stop_loss": "9.63", "target": "10.70",
        }
        r2 = import_confirmed_fill(
            second, paths=self.paths, lock=self.lock,
            account_alias="test-account", now=fixture.NOW,
            assessor=None, fee_estimator=fee_est)
        self.assertEqual(r2["booking_status"], "booked")
        pos = self.read("positions")["positions"][0]
        self.assertEqual(pos["name"], "青岛港")
        self.assertEqual(pos["shares"], 200)
        self.assertEqual(pos["stop_loss"], 9.63)
        self.assertEqual(pos["target"], 10.7)
        self.assertEqual(self.read("trades")[-1]["name"], "青岛港")

    def test_fill_policy_distinguishes_stop_loss_unset_from_real_violation(self):
        unset_gate = {
            "status": "rejected", "gate": "pre_trade_risk",
            "message": "拒单: 无有效止损位 (stop_loss=0).",
            "calc": {"symbol": "601298", "entry": 10.0, "shares": 100, "stop_loss": 0},
        }
        a1 = assess_policy(
            {"symbol": "601298", "side": "buy", "price": "10", "shares": 100},
            assessor=lambda f: unset_gate, now=fixture.NOW)
        self.assertEqual(a1["state"], "FAIL")
        self.assertEqual(a1["policy_substate"], "stop_loss_unset")
        self.assertTrue(a1["needs_exit_plan"])

        budget_gate = {
            "status": "rejected", "gate": "pre_trade_risk",
            "message": "拒单: 单笔风险超预算",
            "calc": {"symbol": "601298", "entry": 10.0, "shares": 100, "stop_loss": 8.0},
        }
        a2 = assess_policy(
            {"symbol": "601298", "side": "buy", "price": "10", "shares": 100, "stop_loss": "8.0"},
            assessor=lambda f: budget_gate, now=fixture.NOW)
        self.assertEqual(a2["state"], "FAIL")
        self.assertEqual(a2["policy_substate"], "rule_violation")
        self.assertFalse(a2["needs_exit_plan"])

    def test_main_assessor_uses_supplied_stop_loss_when_present(self):
        from pathlib import Path
        from test_pr_regressions import functions_from
        base = Path(__file__).resolve().parents[1]
        calls = []

        def stub_gate(symbol, entry, shares, stop, cfg,
                      override=None, ledger=None, *, buy_fee=None):
            calls.append(stop)
            return None

        ns = {"_risk_gate_check": stub_gate, "_load_risk_config": lambda: {}}
        functions_from(base / "main.py", ["_make_fill_assessor"], ns)
        assessor = ns["_make_fill_assessor"]()
        res = assessor(
            {"side": "buy", "symbol": "601298", "price": "10.01",
             "shares": 200, "total_fee": "5.02", "stop_loss": "9.63"},
            {"trades": [], "capital": 50000, "positions": []})
        self.assertIsNone(res)
        self.assertEqual(calls, [9.63])


if __name__ == "__main__":
    unittest.main()
