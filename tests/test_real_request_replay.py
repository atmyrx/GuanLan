"""Actual real-booking replay contracts; temporary AST fixture only."""
import json
import unittest
import test_real_transaction_failures as fixtures

class RealRequestReplayTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RealTransactionFailures(
            methodName="test_buy_cash_failure_preserves_all_ledgers")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.ns = self.fixture.ns

    def buy(self, shares=100):
        return self.ns["position_add"](
            "600000", "TEST", 10, shares, 9, 12,
            request_id="synthetic:real:buy:1")

    def test_buy_replay_returns_original_without_changes(self):
        first = self.buy()
        self.assertEqual(first.get("status"), "added", first)
        before = self.fixture.snapshot()
        self.assertEqual(self.buy(), first)
        self.assertEqual(self.fixture.snapshot(), before)

    def test_same_id_different_quantity_rejected_without_changes(self):
        self.assertEqual(self.buy().get("status"), "added")
        before = self.fixture.snapshot()
        result = self.buy(shares=200)
        self.assertEqual(result.get("status"), "error", result)
        self.assertEqual(result.get("error_code"), "request_id_conflict", result)
        self.assertEqual(self.fixture.snapshot(), before)

    def test_partial_sell_replay_does_not_sell_remaining_shares(self):
        path = self.fixture.paths["POSITIONS_PATH"]
        path.write_text(json.dumps({"positions": [{
            "symbol": "600000", "name": "TEST", "status": "active",
            "shares": 300, "cost": 10, "entry_date": "2020-01-01",
        }]}), encoding="utf-8")
        kwargs = {
            "shares": 100, "request_id": "synthetic:real:sell:1",
        }
        first = self.ns["position_close"]("600000", 11, **kwargs)
        self.assertEqual(first.get("status"), "partial_closed", first)
        before = self.fixture.snapshot()
        second = self.ns["position_close"]("600000", 11, **kwargs)
        self.assertEqual(second, first)
        self.assertEqual(self.fixture.snapshot(), before)
        self.assertEqual(
            json.loads(path.read_bytes())["positions"][0]["shares"], 200)
        trades = json.loads(
            self.fixture.paths["TRADES_PATH"].read_bytes())
        self.assertEqual(len(trades), 1)
        self.assertEqual(
            json.loads(self.fixture.paths["ACCOUNT_PATH"].read_bytes())[
                "available_cash"], 11095)

if __name__ == "__main__":
    unittest.main()