"""Remaining acceptance cases; production functions, temporary ledgers."""
import unittest
from unittest.mock import patch
import main as gl
import test_real_full_dispatch as fixture

class RemainingAcceptanceTests(unittest.TestCase):
    setUp = fixture.RealFullDispatchTests.setUp
    write = fixture.RealFullDispatchTests.write
    read = fixture.RealFullDispatchTests.read
    snapshot = fixture.RealFullDispatchTests.snapshot
    dispatch = fixture.RealFullDispatchTests.dispatch
    buy = fixture.RealFullDispatchTests.buy

    def seed(self):
        self.write("positions.json", {"positions": [{
            "symbol": "600000", "name": "SYNTHETIC", "status": "active",
            "shares": 100, "cost": 10, "stop_loss": 9, "target": 12,
            "entry_date": "2026-10-16", "hwm": 13}]})

    def test_account_watchlist_position_and_halt_commands(self):
        result = self.dispatch("account_set", {
            "total_capital": 200000, "available_cash": 150000})
        self.assertEqual(result["status"], "set")
        self.assertEqual(self.read("account.json")["available_cash"], 150000)
        self.assertEqual(self.dispatch("watchlist_add", {
            "name": "SYNTHETIC"})["status"], "added")
        self.assertEqual(self.dispatch("watchlist_add", {
            "name": "SYNTHETIC"})["status"], "exists")
        self.assertEqual(self.dispatch("watchlist_remove", {})["status"], "removed")
        self.seed()
        result = self.dispatch("position_update", {"stop_loss": 9.5, "target": 14})
        self.assertEqual(result["status"], "success")
        self.assertEqual(self.read("positions.json")["positions"][0]["stop_loss"], 9.5)
        before = self.snapshot()
        self.assertEqual(self.dispatch("position_update", {
            "stop_loss": -1})["status"], "error")
        self.assertEqual(self.snapshot(), before)
        import io
        import json
        from contextlib import redirect_stdout

        output = io.StringIO()
        request = io.StringIO('{"command":"position_remove","symbol":"600000","params":{}}')
        with patch.object(gl.sys, "stdin", request), redirect_stdout(output):
            gl.main()
        envelope = json.loads(output.getvalue())
        self.assertEqual(envelope["status"], "error", envelope)
        self.assertEqual(envelope["error_code"], "unknown_action", envelope)
        self.assertEqual(self.snapshot(), before)
        self.dispatch("risk_halt_reset", {
            "cleared_until": "2026-10-16", "reset_by": "TEST",
            "evidence": "synthetic acceptance"})
        self.assertEqual(self.read("risk_state.json")["reset_by"], "TEST")

    def test_string_override_is_rejected_without_booking(self):
        before = self.snapshot()
        result = self.dispatch("position_add", dict(
            self.buy(), override_market="false", override_by="TEST",
            override_reason="synthetic"))
        self.assertEqual(result["error_code"], "invalid_override_type")
        self.assertEqual(self.snapshot(), before)

    def test_halt_reset_excludes_only_existing_eligible_trades(self):
        day = "2026-10-16"
        loss = {"symbol": "600000", "action": "sell", "date": day,
                "price": 9, "shares": 100, "pnl": -100}
        self.write("trades.json", [loss])
        self.assertEqual(gl._consecutive_loss_count(), 1)
        self.dispatch("risk_halt_reset", {
            "cleared_until": day, "reset_by": "TEST", "evidence": "synthetic"})
        self.assertEqual(gl._consecutive_loss_count(), 0)
        self.write("trades.json", [loss, loss])
        self.assertEqual(gl._consecutive_loss_count(), 1)
        self.assertEqual(gl._consecutive_loss_count(gl.read_trades(), ""), 2)
        self.write("trades.json", [dict(loss, pnl=-101), loss])
        self.assertEqual(gl._consecutive_loss_count(), 2)
        before = (self.root / "risk_state.json").read_bytes()
        self.assertEqual(gl._risk_halt_reset("2099-01-01", "TEST", "fixture")["status"], "error")
        self.assertEqual(gl._risk_halt_reset(day, "   ", "fixture")["status"], "error")
        self.assertEqual((self.root / "risk_state.json").read_bytes(), before)

    def test_trailing_stop_uses_real_formula_and_never_moves_down(self):
        self.seed()
        quotes = [{"代码": "600000", "最新价": 12, "最高": 13}]
        with patch.object(gl, "_sina_batch_quotes", return_value=quotes), \
             patch.object(gl, "get_kline_with_indicators",
                          return_value={"latest": {"ATR": 1}}), \
             patch.object(gl, "_PTA_AVAILABLE", True):
            self.dispatch("update_trailing_stops", {})
            first = self.read("positions.json")["positions"][0]["stop_loss"]
            self.assertEqual(first, 10.5)
            self.dispatch("update_trailing_stops", {})
            self.assertEqual(self.read("positions.json")["positions"][0]["stop_loss"], first)

    def test_nonempty_stress_calculation(self):
        self.seed()
        with patch.object(gl, "_sina_batch_quotes", return_value=[
                {"代码": "600000", "最新价": 10}]), \
             patch.object(gl, "_guess_sector", return_value="synthetic"), \
             patch.object(gl, "_get_sector_betas", return_value={"synthetic": 1}):
            result = self.dispatch("stress_test", {"custom_drop": -10})
        self.assertEqual(len(result["positions"]), 1)
        self.assertEqual(result["summary"]["total_current_value"], 1000)
        self.assertEqual(result["summary"]["total_stressed_value"], 900)

    def test_missing_stress_quote_must_not_report_complete_assets(self):
        self.seed()
        with patch.object(gl, "_sina_batch_quotes", return_value=[]):
            result = self.dispatch("stress_test", {"custom_drop": -10})
        self.assertTrue(
            result.get("error") or
            (result.get("valuation_complete") is False and
             result.get("summary", {}).get("current_assets") is None),
            "Missing held-position quote must not become a complete cash-only valuation")

if __name__ == "__main__":
    unittest.main()