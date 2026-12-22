"""Policy/booking separation using temporary ledgers; no external alerts."""
import json
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
from unittest.mock import Mock
from confirmed_fill import import_confirmed_fill
import test_confirmed_fill_transaction as fixture

class ConfirmedFillPolicyIntegration(unittest.TestCase):
    setUp = fixture.ConfirmedFillTransaction.setUp
    fill = fixture.ConfirmedFillTransaction.fill
    read = fixture.ConfirmedFillTransaction.read
    snapshot = fixture.ConfirmedFillTransaction.snapshot

    def book(self, fill, assessor):
        return import_confirmed_fill(
            fill, paths=self.paths, lock=self.lock,
            account_alias="test-account", now=fixture.NOW,
            assessor=assessor)

    def test_policy_rejection_does_not_deny_confirmed_fact(self):
        assessor = Mock(return_value={
            "status": "rejected", "gate": "pre_trade_risk",
            "message": "synthetic rejection"})
        result = self.book(self.fill(), assessor)
        self.assertEqual(result["booking_status"], "booked")
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertEqual(self.read("account")["available_cash"], 8995)
        trade = self.read("trades")[0]
        self.assertEqual(trade["policy_assessment"], result["policy_assessment"])
        self.assertFalse(trade["policy_assessment"]["trade_time_verified"])
        self.assertEqual(trade["policy_alert"]["delivery_status"], "not_sent")
        self.assertEqual(trade["policy_alert"]["state"], "FAIL")
        assessor.assert_called_once()

    def test_assessment_failure_is_unknown_not_failed_booking(self):
        assessor = Mock(side_effect=RuntimeError("synthetic-private-error"))
        result = self.book(self.fill(), assessor)
        self.assertEqual(result["booking_status"], "booked")
        self.assertEqual(result["policy_status"], "UNKNOWN")
        self.assertNotIn("synthetic-private-error", str(result))
        self.assertEqual(self.read("trades")[0]["policy_alert"]["state"], "UNKNOWN")

    def test_legacy_overlap_pending_until_distinct_confirmed(self):
        first = self.book(self.fill(), assessor=None)
        self.assertEqual(first["booking_status"], "booked")
        doc = self.read("trades")
        doc.append({"symbol": "600000", "action": "buy",
                    "price": 10.0, "shares": 100, "date": "2026-11-02"})
        self.paths["trades"].write_text(json.dumps(doc), encoding="utf-8")
        before = self.snapshot()
        overlap = self.book(self.fill(
            request_id="fixture.tx.2", execution_id="execution-2",
            executed_at="2026-11-02T09:36:00+08:00"), assessor=None)
        self.assertEqual(overlap["reason_code"], "possible_duplicate_existing_entry")
        self.assertEqual(self.snapshot(), before)
        confirmed = self.book(self.fill(
            request_id="fixture.tx.3", execution_id="execution-3",
            executed_at="2026-11-02T09:37:00+08:00",
            evidence_ref="broker app shows two distinct fills"), assessor=None)
        self.assertEqual(confirmed["booking_status"], "booked", confirmed)

    def test_duplicate_does_not_reassess_or_write_another_alert(self):
        assessor = Mock(return_value={
            "status": "rejected", "gate": "market_regime"})
        self.book(self.fill(), assessor)
        before = self.snapshot()
        for rid in ("fixture.tx.1", "fixture.tx.2"):
            result = self.book(self.fill(request_id=rid), assessor)
            self.assertIn(result["booking_status"], ("booked", "duplicate"))
            self.assertEqual(result["policy_status"], "FAIL")
            self.assertEqual(self.snapshot(), before)
        assessor.assert_called_once()

class MainAssessorAdapterTests(unittest.TestCase):
    """Wiring contract for main's gate adapter; AST extraction, no heavy imports."""

    def assessor_with(self, gate):
        from test_pr_regressions import functions_from
        calls = []

        def stub_gate(symbol, entry, shares, stop, cfg,
                      override=None, ledger=None, *, buy_fee=None,
                      basis_total=None):
            calls.append((symbol, entry, shares, stop, override, ledger, buy_fee))
            return gate

        ns = {"_risk_gate_check": stub_gate,
              "_load_risk_config": lambda: {}}
        functions_from(BASE / "main.py", ["_make_fill_assessor"], ns)
        return ns["_make_fill_assessor"](), calls

    def test_sell_skips_gate_and_buy_passes_merged_position(self):
        assessor, calls = self.assessor_with(
            {"status": "rejected", "gate": "pre_trade_risk"})
        held = {"symbol": "600000", "status": "active",
                "cost": 10.5, "shares": 200, "stop_loss": 9}
        self.assertIsNone(assessor(
            {"side": "sell", "symbol": "600000"}, {}))
        self.assertEqual(calls, [])
        view = {"trades": [], "capital": 10000, "positions": [held]}
        result = assessor(
            {"side": "buy", "symbol": "600000",
             "price": "11", "shares": 100, "total_fee": "5.00"}, view)
        self.assertEqual(result["gate"], "pre_trade_risk")
        symbol, entry, shares, stop, override, ledger, buy_fee = calls[-1]
        self.assertEqual((entry, shares, stop, buy_fee), (10.6833, 300, 9, 0))
        self.assertEqual(ledger["positions"], [])
        self.assertEqual(view["positions"], [held])
        self.assertTrue(override["override_market"])

    def test_new_buy_without_stop_records_rejection_not_invention(self):
        assessor, calls = self.assessor_with(
            {"status": "rejected", "gate": "pre_trade_risk"})
        assessor({"side": "buy", "symbol": "601001",
                  "price": "10", "shares": 100, "total_fee": "6.25"},
                 {"trades": [], "capital": 10000, "positions": []})
        symbol, entry, shares, stop, override, ledger, buy_fee = calls[-1]
        self.assertEqual((entry, shares, stop, float(buy_fee)), (10.0, 100, 0, 6.25))


if __name__ == "__main__":
    unittest.main()