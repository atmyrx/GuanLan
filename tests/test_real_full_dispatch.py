"""Full-import dispatcher tests with temporary real-ledger fixtures only."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from filelock import FileLock
import main as gl


class RealFullDispatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        paths = {
            "PLUGIN_DIR": str(self.root),
            "DATA_LOCK": FileLock(str(self.root / "fixture.lock")),
            "POSITIONS_PATH": str(self.root / "positions.json"),
            "TRADES_PATH": str(self.root / "trades.json"),
            "ACCOUNT_PATH": str(self.root / "account.json"),
            "WATCHLIST_PATH": str(self.root / "watchlist.json")}
        for key, value in paths.items():
            p = patch.object(gl, key, value)
            p.start()
            self.addCleanup(p.stop)
        for method in ("get", "post"):
            p = patch.object(gl._req, method,
                             side_effect=AssertionError("network forbidden"))
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(gl, "_market_factor",
                         return_value=(1.0, "synthetic market input", {}))
        self.market = p.start()
        self.addCleanup(p.stop)
        self.write("positions.json", {"positions": []})
        self.write("trades.json", [])
        self.write("account.json",
                   {"total_capital": 100000, "available_cash": 100000})

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value), encoding="utf-8")

    def read(self, name):
        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def snapshot(self):
        return {name: (self.root / name).read_bytes() for name in
                ("positions.json", "trades.json", "account.json")}

    def dispatch(self, action, params):
        output = io.StringIO()
        request = {"command": action, "symbol": "600000", "params": params}
        with patch.object(gl.sys, "stdin", io.StringIO(json.dumps(request))), \
                redirect_stdout(output):
            gl.main()
        envelope = json.loads(output.getvalue())
        self.assertEqual(envelope["status"], "success", envelope)
        return envelope["result"]

    def buy(self):
        return {"name": "SYNTHETIC", "cost": 10, "shares": 200,
                "stop_loss": 9, "target": 12,
                "request_id": "fixture:full:buy"}

    def test_alert_risk_revision_changes_only_for_committed_risk_edits(self):
        with patch("alert_cooldowns.invalidate_symbol_cooldowns", return_value=0):
            self.assertEqual(self.dispatch("position_add", self.buy())["status"], "added")

            def active():
                return self.read("positions.json")["positions"][0]

            original = active()
            version = original.get("risk_version", 0)
            self.dispatch("position_update", {"stop_loss": 9.20})
            changed = active()
            self.assertEqual(changed["risk_version"], version + 1)

            self.dispatch("position_update", {"stop_loss": 9.20})
            self.assertEqual(active(), changed)
            before = self.snapshot()
            result = self.dispatch("position_update", {"target": -1})
            self.assertEqual(result["status"], "error")
            self.assertEqual(self.snapshot(), before)

            self.dispatch("position_update", {"stop_loss": 9})
            restored = active()
            self.assertEqual(restored["stop_loss"], original["stop_loss"])
            self.assertEqual(restored["position_id"], original["position_id"])
            self.assertEqual(restored["risk_version"], version + 2)

    def test_alert_dispatch_reserve_and_ack_across_real_risk_edit(self):
        import alert_cooldowns as alerts

        with patch.object(alerts, "ALERT_COOLDOWNS_PATH",
                          str(self.root / "alert_cooldowns.json")):
            self.assertEqual(self.dispatch("position_add", self.buy())["status"], "added")
            holding = self.read("positions.json")["positions"][0]
            observation = {"code": "600000", "position": True, "severity": "critical",
                           "price": 8.9, "anomaly_types": ["触发止损"]}
            events = alerts.plan_alert_events(observation, {}, position=holding)
            request = {"events": events, "channel": "email"}
            before = self.snapshot()
            attempt = self.dispatch("alert_reserve", request)
            self.assertEqual(attempt["status"], "reserved", attempt)
            legacy = self.dispatch("alert_ack", {"domain": "position",
                                                 "anomaly_type": "触发止损", "price": 8.9})
            self.assertTrue(legacy["cooldown_registered"])
            duplicate = self.dispatch("alert_reserve", request)
            self.assertEqual(duplicate["status"], "not_reserved", duplicate)
            event_id = events[0]["event_id"]
            self.assertEqual(duplicate["decisions"][event_id], "reconcile")
            self.assertEqual(duplicate["pending_attempts"], {event_id: attempt["attempt_id"]})
            ledger, warning = alerts.read_alert_cooldowns()
            self.assertIsNone(warning)
            self.assertIn(legacy["acked"], ledger)
            self.assertEqual(ledger[event_id + "|email"]["attempt_id"], attempt["attempt_id"])
            self.assertEqual(self.snapshot(), before)

            self.dispatch("position_update", {"stop_loss": 9.2})
            stale = self.dispatch("alert_reserve", request)
            self.assertEqual(stale["decisions"][events[0]["event_id"]], "stale")
            receipt = {"channel": "email", "attempt_id": attempt["attempt_id"],
                       "outcome": "delivered"}
            before = self.snapshot()
            recorded = self.dispatch("alert_delivery_ack", receipt)
            self.assertEqual(recorded["status"], "recorded", recorded)
            self.assertEqual(recorded["cooldowns_started"], 0)
            self.assertEqual(self.dispatch("alert_delivery_ack", receipt)["status"],
                             "already_recorded")
            self.assertEqual(self.snapshot(), before)
            updated = self.read("positions.json")["positions"][0]
            latest = alerts.plan_alert_events(observation, {}, position=updated)
            self.assertEqual(self.dispatch(
                "alert_reserve", {"events": latest, "channel": "email"})["status"],
                "reserved")

    def test_lifecycle_identity_and_read_only_audit_queue(self):
        with patch("alert_cooldowns.invalidate_symbol_cooldowns", return_value=0):
            buy = self.buy()
            first = self.dispatch("position_add", buy)
            self.assertEqual(first["status"], "added", first)
            trace = self.root / "real_lifecycle.jsonl"
            original = trace.read_bytes()
            self.assertEqual(self.dispatch("position_add", buy), first)
            self.assertEqual(trace.read_bytes(), original)

            change = {"stop_loss": 9.2}
            self.dispatch("position_update", change)
            updated = trace.read_bytes()
            self.dispatch("position_update", change)
            self.assertEqual(trace.read_bytes(), updated)
            self.dispatch("position_close", {"sell_price": 11, "shares": 100})
            self.dispatch("position_close", {"sell_price": 11})
            reopened = self.dispatch("position_add", dict(buy, request_id="fixture:reopen"))
            self.assertEqual(reopened["status"], "added", reopened)

        events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["event_type"] for e in events], [
            "POSITION_OPENED", "STOP_AMENDED", "POSITION_REDUCED",
            "POSITION_CLOSED", "POSITION_OPENED",
        ])
        first_id = events[0]["position_id"]
        self.assertTrue(all(e["position_id"] == first_id for e in events[:4]))
        self.assertNotEqual(events[4]["position_id"], first_id)
        self.assertEqual((events[1]["before"]["stop_loss"], events[1]["after"]["stop_loss"]),
                         (9, 9.2))
        before = self.snapshot(), trace.read_bytes()
        queue = self.dispatch("audit_queue", {"domain": "real"})
        self.assertEqual(queue["status"], "partial")
        self.assertIn("reviews.jsonl", queue["missing_sources"])
        self.assertEqual([r["position_id"] for r in queue["unreviewed_closed_positions"]],
                         [first_id])
        self.assertEqual(len(queue["unlinked_executions"]), 4)
        self.assertEqual(self.dispatch("audit_queue", {"domain": "real"}), queue)
        self.assertEqual((self.snapshot(), trace.read_bytes()), before)

        journal = self.root / ".real-ledger-recovery.json"
        journal.write_bytes(b"pending fixture")
        blocked = self.dispatch("audit_queue", {"domain": "real"})
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(journal.read_bytes(), b"pending fixture")
        self.assertEqual((self.snapshot(), trace.read_bytes()), before)
    def test_buy_partial_close_and_replays(self):
        buy = self.buy()
        first = self.dispatch("position_add", buy)
        self.assertEqual(first["status"], "added", first)
        buy_fee = gl._calc_fees("600000", 10, 200, "buy")["total_fee"]
        self.assertEqual(self.read("account.json")["available_cash"],
                         round(100000 - 2000 - buy_fee, 2))
        before = self.snapshot()
        self.assertEqual(self.dispatch("position_add", buy), first)
        self.assertEqual(self.snapshot(), before)
        cost = self.read("positions.json")["positions"][0]["cost"]
        for price, quantity, expected, request_id in (
                (11, 100, "partial_closed", "fixture:full:partial"),
                (12, None, "closed", "fixture:full:close")):
            params = {"sell_price": price, "request_id": request_id}
            if quantity is not None:
                params["shares"] = quantity
            result = self.dispatch("position_close", params)
            self.assertEqual(result["status"], expected, result)
            before = self.snapshot()
            self.assertEqual(self.dispatch("position_close", params), result)
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.read("positions.json")["positions"][0]["cost"], cost)
        fees = sum(gl._calc_fees("600000", price, shares, side)["total_fee"]
                   for price, shares, side in
                   ((10, 200, "buy"), (11, 100, "sell"), (12, 100, "sell")))
        self.assertEqual(self.read("account.json")["available_cash"],
                         round(100300 - fees, 2))
        self.assertEqual(len(self.read("trades.json")), 3)
        self.assertEqual(self.read("positions.json")["positions"][0]["status"],
                         "closed")
        self.assertFalse((self.root / ".real-ledger-recovery.json").exists())

    def test_committed_fills_carry_followup_intents_once(self):
        trace = self.root / "real_lifecycle.jsonl"
        actions = [
            ("position_add", self.buy(), "added", ["initial_exit_plan_review"]),
            ("position_increase",
             {"cost": 10, "shares": 100, "request_id": "fixture:linkage:increase"},
             "increased", ["increased_position_review"]),
            ("position_close",
             {"sell_price": 11, "shares": 100, "request_id": "fixture:linkage:reduce"},
             "partial_closed", ["sale_evaluation", "remaining_position_review"]),
            ("position_close",
             {"sell_price": 12, "request_id": "fixture:linkage:close"},
             "closed", ["sale_evaluation", "closed_position_review"]),
            ("position_add", dict(self.buy(), request_id="fixture:linkage:reopen"),
             "added", ["initial_exit_plan_review"]),
        ]
        cycles = []
        for action, params, status, work in actions:
            result = self.dispatch(action, params)
            self.assertEqual(result["status"], status, result)
            event = json.loads(trace.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(event["followup_intents"], work)
            trade = self.read("trades.json")[-1]
            self.assertEqual(event["event_id"], trade["event_id"])
            self.assertEqual(event["position_id"], trade["position_id"])
            cycles.append(event["position_id"])
            before = self.snapshot(), trace.read_bytes()
            self.assertEqual(self.dispatch(action, params), result)
            self.assertEqual((self.snapshot(), trace.read_bytes()), before)
        self.assertEqual(len(set(cycles[:4])), 1)
        self.assertNotEqual(cycles[0], cycles[4])
        self.assertEqual(len(self.read("trades.json")), 5)
        before = self.snapshot(), trace.read_bytes()
        queue = self.dispatch("audit_queue", {"domain": "real"})
        followups = queue["recorded_booking_followups"]
        self.assertEqual([item["work_kind"] for item in followups],
                         [work for _, _, _, intents in actions for work in intents])
        self.assertEqual(len({(item["event_id"], item["work_kind"])
                              for item in followups}), 7)
        self.assertTrue(all(item["scope"] == "intent_recorded_not_execution_result"
                            for item in followups))
        self.assertEqual((self.snapshot(), trace.read_bytes()), before)

    def test_oversell_rejected_before_fee_calculation_without_any_writes(self):
        self.dispatch("position_add", self.buy())
        before = self.snapshot()
        params = {"sell_price": 11, "shares": 201,
                  "request_id": "fixture:full:oversell"}
        with patch.object(gl, "_calc_fees",
                          side_effect=AssertionError("oversell must not reach fee math")):
            result = self.dispatch("position_close", params)
        self.assertEqual(result["status"], "error", result)
        self.assertEqual(result["error_code"], "shares_conflict", result)
        self.assertEqual(self.snapshot(), before)

    def test_new_buy_stages_final_position_once(self):
        original_save = gl.save_positions
        staged = []

        def capture(positions):
            import copy
            staged.append(copy.deepcopy(positions))
            return original_save(positions)

        expected = round(
            (2000 + gl._calc_fees("600000", 10, 200, "buy")["total_fee"]) / 200, 4)
        with patch.object(gl, "save_positions", side_effect=capture):
            result = self.dispatch("position_add", self.buy())
        self.assertEqual(result["status"], "added", result)
        self.assertEqual(len(staged), 1)
        self.assertEqual(staged[0][0]["cost"], expected)
        self.assertEqual(staged[0][0]["shares"], 200)

    def test_import_fill_dispatcher_books_fact_and_marks_policy(self):
        params = {"request_id": "fixture:fill:1",
                  "execution_id": "exec-1", "side": "buy",
                  "executed_at": "2026-11-02T09:35:00+08:00",
                  "price": 10, "shares": 200, "total_fee": 5,
                  "evidence_type": "manual_confirmation",
                  "evidence_ref": "synthetic broker record"}
        result = self.dispatch("import_fill", params)
        self.assertEqual(result["booking_status"], "booked", result)
        # Fresh import without a stop -> Rule 1 rejection recorded, not invented.
        self.assertEqual(result["policy_status"], "FAIL", result)
        self.assertEqual(result["policy_status"], result["policy_assessment"]["state"])
        position = self.read("positions.json")["positions"][0]
        self.assertEqual((position["symbol"], position["shares"]), ("600000", 200))
        self.assertEqual(self.read("account.json")["available_cash"], 100000 - 2005)
        trade = self.read("trades.json")[0]
        self.assertEqual(trade["fee_mode"], "actual")
        self.assertEqual(trade["policy_status"], "FAIL")
        before = self.snapshot()
        replay = self.dispatch("import_fill", params)
        self.assertIn(replay["booking_status"], ("booked", "duplicate"))
        self.assertEqual(self.snapshot(), before)

    def test_date_only_import_dispatcher_uses_fee_engine_and_books_once(self):
        self.write("trades.json", [
            {"symbol": "603816", "date": "2026-11-27", "action": "sell",
             "price": 25.38, "shares": 100, "cash_credit": 2531.71}])
        params = {"request_id": "fixture:dated-fill:1", "side": "buy",
                  "trade_date": "2026-11-27", "price": 10.01, "shares": 200,
                  "evidence_ref": "synthetic manual confirmation"}
        config = {"stock_rate": 0.0002854, "etf_rate": 0.00025, "minimum": 5}
        with patch.object(gl, "read_fee_config", return_value=config):
            result = self.dispatch("import_fill", params)
            self.assertEqual(result["booking_status"], "booked", result)
            self.assertEqual(result["policy_status"], "FAIL")
            self.assertEqual(result["fee_mode"], "estimated")
            self.assertEqual(result["fees_estimated_total"], 5.02)
            self.assertTrue(result["fee_reconciliation_pending"])
            self.assertIsNone(result["executed_at"])
            self.assertEqual(self.read("account.json")["available_cash"], 97992.98)
            position = self.read("positions.json")["positions"][0]
            self.assertEqual(position["shares"], 200)
            self.assertIsNone(position["stop_loss"])
            trade = self.read("trades.json")[-1]
            self.assertEqual(trade["date"], "2026-11-27")
            self.assertIsNone(trade["executed_at"])
            self.assertNotIn("fees_actual_total", trade)
            self.assertEqual(trade["fees_estimated_total"], 5.02)
            self.assertTrue(trade["recorded_at"])
            trace = self.root / "real_lifecycle.jsonl"
            trace_before = trace.read_bytes()
            events = [json.loads(line) for line in trace_before.splitlines() if line.strip()]
            self.assertEqual(len(events), 1)
            event = events[0]
            self.assertEqual(event["event_type"], "CONFIRMED_FILL_IMPORTED")
            self.assertEqual(event["followup_intents"], ["initial_exit_plan_review"])
            self.assertEqual(event["event_id"], trade["event_id"])
            self.assertEqual(event["position_id"], trade["position_id"])
            before_replay = self.snapshot()
            self.assertEqual(self.dispatch("import_fill", params)["booking_status"], "booked")
            self.assertEqual(self.snapshot(), before_replay)
            self.assertEqual(trace.read_bytes(), trace_before)
            before = self.snapshot()
            replay = self.dispatch("import_fill", params)
            self.assertIn(replay["booking_status"], ("booked", "duplicate"))
            self.assertEqual(self.snapshot(), before)

    def test_actual_stop_gate_rejects_without_booking(self):
        import request_receipts as receipts
        params = self.buy()
        params["stop_loss"] = 11
        before = self.snapshot()
        account_before = self.read("account.json")
        result = self.dispatch("position_add", params)
        self.assertEqual(result["status"], "rejected", result)
        self.market.assert_not_called()
        after = self.snapshot()
        self.assertEqual(after["positions.json"], before["positions.json"])
        self.assertEqual(after["trades.json"], before["trades.json"])
        account_after = self.read("account.json")
        ledger = account_after.pop(receipts.FIELD)
        self.assertEqual(account_after, account_before)
        self.assertEqual(set(ledger), {params["request_id"]})
        entry = ledger[params["request_id"]]
        self.assertEqual(set(entry), {"digest", "result"})
        self.assertRegex(entry["digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(entry["result"], result)
        self.assertEqual(self.dispatch("position_add", params), result)
        self.assertEqual(self.snapshot(), after)
        self.market.assert_not_called()

    def test_rejection_without_request_id_preserves_all_bytes(self):
        params = self.buy()
        params.pop("request_id")
        params["stop_loss"] = 11
        before = self.snapshot()
        result = self.dispatch("position_add", params)
        self.assertEqual(result["status"], "rejected", result)
        self.market.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_request_conflict_preserves_ledgers(self):
        params = self.buy()
        self.assertEqual(self.dispatch("position_add", params)["status"], "added")
        before = self.snapshot()
        params["shares"] = 300
        result = self.dispatch("position_add", params)
        self.assertEqual(result["error_code"], "request_id_conflict", result)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()