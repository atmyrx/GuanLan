"""A2 decision audit tests; temporary ledgers only."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from filelock import FileLock

from decision_audit import judgment_link, judgment_record, review_submit
from judgment_identity import is_scoreable_forecast
from ledger_guard import recovered_access
from ledger_recovery import RecoveryStore
from request_receipts import ReceiptConflict


class DecisionAuditA2(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock = FileLock(str(self.root / "guanlan.lock"))
        self.now = datetime.now(timezone(timedelta(hours=8)))
        self.params = {
            "request_id": "fixture:judgment", "domain": "real",
            "record_kind": "action_rationale", "thesis": "follow the exit plan",
            "invalidation": "exit evidence disproven",
            "evidence_dims": {"technical": {
                "as_of": self.now.date().isoformat(), "summary": "synthetic"}},
        }

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding="utf-8")

    def register(self, **changes):
        return judgment_record(
            self.root, self.lock, "600000", dict(self.params, **changes),
            agent="fixture", model_version="fixture", framework_hash="fixture")

    def test_registration_is_idempotent_and_reason_only_is_not_scoreable(self):
        result = self.register()
        ledger = self.root / "judgments.jsonl"
        before = ledger.read_bytes()
        self.assertEqual(self.register(), result)
        self.assertEqual(ledger.read_bytes(), before)
        self.assertEqual(len(before.splitlines()), 1)
        row = json.loads(before)
        evidence = self.root / row["evidence"]
        self.assertEqual(sha256(evidence.read_bytes()).hexdigest(),
                         row["evidence_sha256"])
        self.assertFalse(is_scoreable_forecast(row))
        self.assertTrue(is_scoreable_forecast({"direction": "up"}))
        with self.assertRaises(ReceiptConflict):
            self.register(thesis="different interpretation")
        with self.assertRaises(ValueError):
            self.register(request_id="fixture:invalid", probability=.6)
        self.assertEqual(ledger.read_bytes(), before)

    def test_link_distinguishes_late_unknown_and_wrong_scope(self):
        jid = self.register()["judgment_id"]
        with self.lock:
            late = judgment_link(self.root, "real", "600000", jid,
                                 executed_at=(self.now - timedelta(minutes=5)).isoformat())
            unknown = judgment_link(self.root, "real", "600000", jid)
            wrong = judgment_link(self.root, "paper", "600000", jid)
        self.assertEqual(late["timing_class"], "retrospective_explanation")
        self.assertEqual(unknown["timing_class"], "unverified")
        self.assertEqual(wrong["judgment_link_status"], "scope_mismatch")

    def test_profitable_rule_break_does_not_count_as_compliant(self):
        pid = "pos.real.fixture"
        self.write("positions.json", {"positions": [{
            "symbol": "600000", "status": "closed", "position_id": pid,
            "entry_date": "2026-11-10", "closed": "2026-11-12"}]})
        self.write("trades.json", [
            {"position_id": pid, "symbol": "600000", "action": "buy", "shares": 200},
            {"position_id": pid, "symbol": "600000", "action": "sell", "shares": 100, "pnl": 15},
            {"position_id": pid, "symbol": "600000", "action": "sell", "shares": 100, "pnl": 25},
        ])
        params = {"request_id": "fixture:review", "domain": "real",
                  "position_id": pid, "plan_adherence": "broke_plan",
                  "thesis_verification": "unknown", "lesson_hypothesis": "follow the plan"}
        paths = [self.root / name for name in ("positions.json", "trades.json")]
        before = [p.read_bytes() for p in paths]
        result = review_submit(self.root, self.lock, params)
        self.assertEqual(result["review"]["quadrant"], "lucky_violation")
        self.assertEqual(result["review"]["facts_digest"]["net_pnl"], 40)
        self.assertIsNone(result["review"]["facts_digest"]["realized_r_multiple"])
        self.assertEqual(review_submit(self.root, self.lock, params), result)
        self.assertEqual([p.read_bytes() for p in paths], before)

    def test_execution_metrics_use_original_stop_and_net_cashflows(self):
        from calibration_monthly import review_summary

        pid = "pos.paper.fixture"
        self.write("paper_positions.json", {"positions": [{
            "symbol": "600000", "group": "exp", "status": "closed",
            "position_id": pid, "stop_loss": 10.8,
            "entry_date": "2026-11-10", "closed_date": "2026-11-12"}]})
        shared = {"position_id": pid, "symbol": "600000"}
        trades = [
            dict(shared, action="buy", price=10, shares=200, cash_debit=2005,
                 initial_stop_loss=9, fees={"total_fee": 5}),
            dict(shared, action="sell", price=11, shares=100, pnl=92.5,
                 fees={"total_fee": 5}, exec_type="deferred_sell",
                 slippage_class="exec_delayed", trigger_price=11.2),
            dict(shared, action="sell", price=10, shares=100, pnl=-7.5,
                 fees={"total_fee": 5}, slippage_class="delayed_execution",
                 trigger_price=9.9),
        ]
        (self.root / "paper_trades.jsonl").write_text(
            "".join(json.dumps(t) + "\n" for t in trades), encoding="utf-8")
        result = review_submit(self.root, self.lock, {
            "domain": "paper", "request_id": "fixture:metrics", "position_id": pid,
            "plan_adherence": "followed_plan", "thesis_verification": "unknown",
            "lesson_hypothesis": "synthetic"})
        facts = result["review"]["facts_digest"]
        self.assertEqual((facts["net_pnl"], facts["fees_total"], facts["planned_r_amount"]),
                         (85, 15, 205))
        self.assertAlmostEqual(facts["net_return_on_buy_debit"], 85 / 2005)
        groups = review_summary(self.root / "reviews.jsonl", None)["execution_by_group"]
        exp = groups["paper:exp"]
        self.assertEqual(exp["realized_net_r_multiple"], {"n": 1, "mean": round(85/205, 4)})
        self.assertAlmostEqual(exp["fee_to_buy_debit"]["mean"], 15 / 2005)
        for label, cost in (("exec_delayed", 20), ("delayed_execution", -10)):
            metric = exp["sell_delay_by_class"][label]
            self.assertEqual(metric["recorded_events"], 1)
            self.assertAlmostEqual(metric["affected_holding_cost_to_buy_debit"]["mean"],
                                   cost / 2005)
        self.assertEqual(groups["paper:ctrl_b"]["equal_weight_net_return"],
                         {"n": 0, "mean": None})
    def test_existing_default_guard_recovers_new_receipt_participant(self):
        names = {"paper_positions.json", "paper_trades.jsonl",
                 "paper_account.json", "judgments.jsonl"}
        store = RecoveryStore(self.root, names | {"decision_receipts.json"})
        with self.lock:
            store.prepare({"decision_receipts.json": b"{}"})
            store.apply_one("decision_receipts.json")
        with recovered_access(self.root, names, self.lock):
            self.assertFalse((self.root / "decision_receipts.json").exists())

    def test_paper_update_ratchet_and_replay(self):
        import paper_trading as paper

        self.write("paper_positions.json", {"positions": [{
            "symbol": "600000", "status": "active", "shares": 100,
            "cost": 10, "stop_loss": 9, "target": 12, "group": "exp"}]})
        self.write("paper_account.json", {"paper_capital": 10000, "available_cash": 8995})
        paths = {key: str(self.root / name) for key, name in (
            ("P_POSITIONS", "paper_positions.json"), ("P_TRADES", "paper_trades.jsonl"),
            ("P_ACCOUNT", "paper_account.json"), ("P_JUDGMENTS", "judgments.jsonl"))}
        params = {"request_id": "fixture:paper-update", "reason": "synthetic",
                  "reason_code": "trail_stop", "stop_loss": 9.2}
        with patch.multiple(paper, **paths):
            def update(**changes):
                return paper.handle("paper_update", dict(params, **changes),
                                    "600000", {}, host={"DATA_LOCK": self.lock})
            self.assertEqual(update(stop_loss=8)["error_code"], "stop_cannot_be_lowered")
            self.assertFalse((self.root / "paper_trades.jsonl").exists())
            result = update()
            self.assertEqual(result["status"], "updated")
            self.assertEqual(result["event"]["after"]["risk_version"], 1)
            self.assertEqual(update(), result)
            trade = (self.root / "paper_trades.jsonl").read_bytes()
            self.assertEqual(len(trade.splitlines()), 1)
            account = json.loads((self.root / "paper_account.json").read_bytes())
            self.assertEqual(account["available_cash"], 8995)


if __name__ == "__main__":
    unittest.main()