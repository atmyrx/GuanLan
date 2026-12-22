"""Actual paper request replay contracts; synthetic ledgers only."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import test_pr_regressions as fixtures

class PaperRequestReplayTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PaperRegression(
            methodName="test_zero_conviction_is_recorded")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.paper = self.fixture.paper
        self.host = self.fixture.host

    def snapshot(self):
        return {
            key: Path(getattr(self.paper, key)).read_bytes()
            if Path(getattr(self.paper, key)).exists() else None
            for key in ("P_POSITIONS", "P_ACCOUNT", "P_TRADES", "P_JUDGMENTS")
        }

    def buy(self, **overrides):
        params = dict(self.fixture.params, request_id="synthetic:buy:1")
        params.update(overrides)
        return self.paper.handle(
            "paper_buy", params, "600000", {}, host=self.host)

    def test_buy_replay_returns_original_without_changes(self):
        first = self.buy()
        self.assertEqual(first.get("status"), "added", first)
        before = self.snapshot()
        second = self.buy()
        self.assertEqual(second, first)
        self.assertEqual(self.snapshot(), before)

    def test_same_id_different_quantity_rejected_without_changes(self):
        first = self.buy()
        self.assertEqual(first.get("status"), "added", first)
        before = self.snapshot()
        result = self.buy(shares=200)
        self.assertEqual(result.get("status"), "error", result)
        self.assertEqual(result.get("error_code"), "request_id_conflict", result)
        self.assertEqual(self.snapshot(), before)

    def test_partial_sell_replay_does_not_sell_remaining_shares(self):
        self.fixture.seed_position()
        path = Path(self.paper.P_POSITIONS)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["positions"][0]["shares"] = 300
        path.write_text(json.dumps(data), encoding="utf-8")
        params = {
            "intent": "partial_profit", "shares": 100,
            "request_id": "synthetic:sell:1",
        }
        with patch.object(self.paper, "_t1_sellable",
                          return_value=(True, False)):
            first = self.paper.handle(
                "paper_sell", params, "600000", {}, host=self.host)
            self.assertEqual(first.get("status"), "closed", first)
            before = self.snapshot()
            second = self.paper.handle(
                "paper_sell", params, "600000", {}, host=self.host)
        self.assertEqual(second, first)
        self.assertEqual(self.snapshot(), before)
        positions = json.loads(path.read_bytes())["positions"]
        self.assertEqual(positions[0]["shares"], 200)
        trades = Path(self.paper.P_TRADES).read_bytes().splitlines()
        self.assertEqual(len(trades), 1)

if __name__ == "__main__":
    unittest.main()