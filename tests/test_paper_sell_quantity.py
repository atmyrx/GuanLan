"""Explicit invalid sell quantities must never become full liquidation."""
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import test_pr_regressions as fixtures

class PaperSellQuantityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.PaperRegression(
            methodName="test_zero_conviction_is_recorded")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.seed_position()
        self.paper = self.fixture.paper
        self.host = self.fixture.host

    def snapshot(self):
        return {
            key: Path(getattr(self.paper, key)).read_bytes()
            if Path(getattr(self.paper, key)).exists() else None
            for key in ("P_POSITIONS", "P_ACCOUNT", "P_TRADES", "P_JUDGMENTS")
        }

    def test_explicit_invalid_quantities_fail_before_market_access(self):
        values = (0, "0", -1, True, False, 100.5, "100.5",
                  float("nan"), float("inf"), "", None)
        for value in values:
            with self.subTest(value=repr(value)):
                before = self.snapshot()
                quote = Mock(side_effect=AssertionError("unexpected market access"))
                with patch.dict(self.host, {"get_realtime_quote": quote}):
                    with patch.object(self.paper, "_t1_sellable") as calendar:
                        result = self.paper.handle(
                            "paper_sell",
                            {"intent": "discipline", "shares": value},
                            "600000", {}, host=self.host)
                self.assertEqual(result.get("status"), "error", result)
                quote.assert_not_called()
                calendar.assert_not_called()
                self.assertEqual(self.snapshot(), before)

    def test_params_zero_is_not_replaced_by_top_level_quantity(self):
        before = self.snapshot()
        with patch.object(self.paper, "_t1_sellable") as calendar:
            result = self.paper.handle(
                "paper_sell", {"intent": "discipline", "shares": 0},
                "600000", {"shares": 100}, host=self.host)
        self.assertEqual(result.get("status"), "error", result)
        calendar.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_omitted_quantity_preserves_full_close(self):
        with patch.object(self.paper, "_t1_sellable",
                          return_value=(True, False)):
            result = self.paper.handle(
                "paper_sell", {"intent": "discipline"},
                "600000", {}, host=self.host)
        self.assertEqual(result.get("status"), "closed", result)
        self.assertEqual(result["shares"], 100)
        self.assertEqual(
            self.paper.read_paper_positions()[0]["status"], "closed")

if __name__ == "__main__":
    unittest.main()