"""Unknown-risk consumers with full main import and isolated ledger paths."""
import unittest
from unittest.mock import patch
import main as gl
import test_real_full_dispatch as fixture


class UnknownRiskConsumers(unittest.TestCase):
    setUp = fixture.RealFullDispatchTests.setUp
    write = fixture.RealFullDispatchTests.write
    read = fixture.RealFullDispatchTests.read
    snapshot = fixture.RealFullDispatchTests.snapshot

    def seed(self, stop=None, target=None):
        self.write("positions.json", {"positions": [{
            "symbol": "600000", "name": "SYNTHETIC", "status": "active",
            "shares": 100, "cost": 10, "stop_loss": stop,
            "target": target, "entry_date": "2026-11-02"}]})

    def test_explicit_unknown_is_readable_but_invalid_values_still_rejected(self):
        self.seed()
        before = self.snapshot()
        position = gl.read_positions()[0]
        self.assertIsNone(position["stop_loss"])
        self.assertIsNone(position["target"])
        self.assertEqual(self.snapshot(), before)
        for invalid in (True, -1, "unknown", float("inf")):
            with self.subTest(invalid=repr(invalid)):
                self.seed(stop=invalid)
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    gl.read_positions()
                self.assertEqual(self.snapshot(), before)

    def test_summary_distinguishes_known_value_from_unknown_risk(self):
        self.seed()
        before = self.snapshot()
        quotes = [{"代码": "600000", "最新价": 12, "涨跌幅": 1}]
        with patch.object(gl, "_sina_batch_quotes", return_value=quotes), \
                patch.object(gl, "_calc_atr_trailing_stop",
                             side_effect=AssertionError("no invented stop")):
            result = gl.portfolio_summary()
        row = result["positions"][0]
        self.assertIsNone(row["dist_stop_pct"])
        self.assertIsNone(row["dist_target_pct"])
        self.assertIsNone(row["atr_stop_loss"])
        self.assertIn("风控参数缺失", row["warning"])
        self.assertFalse(result["account"]["risk_parameters_complete"])
        self.assertTrue(result["account"]["valuation_complete"])
        self.assertEqual(result["account"]["market_value"], 1200)
        self.assertEqual(self.snapshot(), before)

    def test_trailing_does_not_invent_unknown_stop_or_modify_position(self):
        self.seed()
        before = self.snapshot()
        quotes = [{"代码": "600000", "最新价": 12, "最高": 13}]
        with patch.object(gl, "_sina_batch_quotes", return_value=quotes), \
                patch.object(gl, "_calc_atr_trailing_stop",
                             side_effect=AssertionError("no invented stop")):
            result = gl.update_trailing_stops()
        self.assertEqual(result["updated"], 0)
        self.assertIn("600000", result["risk_parameters_missing"])
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()