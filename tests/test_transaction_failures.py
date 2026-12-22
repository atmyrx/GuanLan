"""Cross-file failure contracts; synthetic paper ledgers only."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import test_pr_regressions as fixtures


class TransactionFailures(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PaperRegression(
            methodName="test_zero_conviction_is_recorded")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.paper = self.fixture.paper
        self.host = self.fixture.host
        self.files = [
            Path(getattr(self.paper, key))
            for key in ("P_POSITIONS", "P_TRADES", "P_ACCOUNT", "P_JUDGMENTS")
        ]
        root = Path(self.fixture.tmp.name).resolve()
        for path in self.files:
            self.assertEqual(path.resolve().parent, root)

    def snapshot(self):
        return {
            str(p): p.read_bytes() if p.exists() else None
            for p in self.files
        }

    def test_buy_account_failure_does_not_leave_partial_ledgers(self):
        before = self.snapshot()
        with patch.object(
                self.paper, "save_paper_account",
                side_effect=OSError("synthetic account write failure")):
            result = self.paper.handle(
                "paper_buy", self.fixture.params, "600000", {},
                host=self.host)
        self.assertEqual(result.get("status"), "error", result)
        self.assertEqual(
            before, self.snapshot(),
            "failed buy left positions/trades without matching cash")

    def test_sell_trade_failure_does_not_credit_cash(self):
        self.fixture.seed_position()
        # Isolate persistence failure from calendar/network availability.
        with patch.object(self.paper, "_t1_sellable",
                          return_value=(True, False)):
            before = self.snapshot()
            with patch.object(
                    self.paper, "append_paper_trade",
                    side_effect=OSError("synthetic trade write failure")):
                result = self.paper.handle(
                    "paper_sell", {"intent": "discipline"}, "600000", {},
                    host=self.host)
        self.assertEqual(result.get("status"), "error", result)
        cash = json.loads(Path(self.paper.P_ACCOUNT).read_text(
            encoding="utf-8"))["available_cash"]
        self.assertEqual(
            cash, 100000,
            "failed sell credited cash while position remained active")
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()