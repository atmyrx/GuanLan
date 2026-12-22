"""Final booking boundaries; synthetic temporary ledgers only."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
import test_real_transaction_failures as real_fixtures
import test_pr_regressions as paper_fixtures

BASE = Path(__file__).resolve().parents[1]

class FinalRealBookingBoundaries(unittest.TestCase):
    def setUp(self):
        self.fixture = real_fixtures.RealTransactionFailures(
            "test_buy_cash_failure_preserves_all_ledgers")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.ns = self.fixture.ns
        self.paths = self.fixture.paths
        paper_fixtures.functions_from(
            BASE / "main.py", ["account_set"], self.ns)

    def test_missing_account_blocks_buy_and_sell_without_writes(self):
        self.paths["ACCOUNT_PATH"].unlink()
        before = {
            k: p.read_bytes() for k, p in self.paths.items()
            if k != "ACCOUNT_PATH"}
        for action in ("buy", "sell"):
            with self.subTest(action=action):
                result = (
                    self.ns["position_add"]("600000", "TEST", 10, 100, 9, 12)
                    if action == "buy"
                    else self.ns["position_close"]("600000", 11))
                self.assertEqual(result.get("error_code"),
                                 "booking_account_missing", result)
                self.assertFalse(self.paths["ACCOUNT_PATH"].exists())
                self.assertEqual(before, {
                    k: p.read_bytes() for k, p in self.paths.items()
                    if k != "ACCOUNT_PATH"})

    def test_existing_history_requires_explicit_initial_cash(self):
        self.paths["ACCOUNT_PATH"].unlink()
        self.paths["TRADES_PATH"].write_text(json.dumps([{
            "symbol": "600000", "action": "buy", "date": "2020-01-01",
            "shares": 100, "price": 10}]), encoding="utf-8")
        before = self.paths["TRADES_PATH"].read_bytes()
        result = self.ns["account_set"](10000)
        self.assertEqual(result.get("error_code"), "explicit_cash_required")
        self.assertFalse(self.paths["ACCOUNT_PATH"].exists())
        result = self.ns["account_set"](10000, available_cash=8995)
        self.assertEqual(result.get("status"), "set", result)
        self.assertEqual(result["available_cash"], 8995)
        self.assertEqual(self.paths["TRADES_PATH"].read_bytes(), before)

    def test_empty_account_initialization_remains_supported(self):
        self.paths["ACCOUNT_PATH"].unlink()
        result = self.ns["account_set"](10000)
        self.assertEqual(result.get("status"), "set", result)
        self.assertEqual(result["available_cash"], 10000)

class FinalPaperQuoteBoundary(unittest.TestCase):
    def test_risk_delay_expires_original_quote_without_second_calendar_call(self):
        fixture = paper_fixtures.PaperRegression(
            "test_zero_conviction_is_recorded")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        paper, host = fixture.paper, fixture.host
        instant = [datetime(2026, 10, 19, 10, 0,
                            tzinfo=timezone(timedelta(hours=8)))]

        class MovingDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                value = instant[0]
                return (value.astimezone(tz) if tz is not None
                        else value.replace(tzinfo=None))

        paper.datetime = MovingDatetime
        calendar_calls = []
        calendar = host["_tushare_api"]

        def tracked_calendar(*args, **kwargs):
            calendar_calls.append(args[0])
            return calendar(*args, **kwargs)

        def delayed_risk(*args, **kwargs):
            instant[0] += timedelta(seconds=121)
            return None

        host["_tushare_api"] = tracked_calendar
        host["_risk_gate_check"] = delayed_risk
        before = Path(paper.P_ACCOUNT).read_bytes()
        result = paper.handle(
            "paper_buy", fixture.params, "600000", {}, host=host)
        self.assertEqual(result.get("status"), "rejected", result)
        self.assertEqual(result.get("reason"), "quote_timestamp_invalid_or_stale")
        self.assertEqual(calendar_calls, ["trade_cal"])
        self.assertEqual(Path(paper.P_ACCOUNT).read_bytes(), before)
        self.assertFalse(Path(paper.P_POSITIONS).exists())
        self.assertFalse(Path(paper.P_SNAPDIR).exists())

if __name__ == "__main__":
    unittest.main()