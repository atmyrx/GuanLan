"""Actual stock_screen -> batch_screen propagation; synthetic inputs only."""
import json
import unittest
from test_q5_safety_contract import Q5SafetyContract, load_functions


class Q5BatchPropagation(unittest.TestCase):
    def batch(self, group, field, value):
        single = Q5SafetyContract().screen(group, field, value)
        ns = {"stock_screen": lambda symbol: single,
              "_generate_fv_hash": lambda: "[fv:fixture]"}
        load_functions(["batch_screen"], ns)
        batch = ns["batch_screen"](["600000"], with_flow=False)
        # Production serialization rejects NaN/Infinity: unknowns must be null.
        json.dumps(batch, allow_nan=False)
        return single, batch

    def test_required_state_and_eligibility_propagate(self):
        for group, field, value, state in (
                ("A", "debt_to_assets", None, "UNKNOWN"),
                ("A", "debt_to_assets", float("nan"), "UNKNOWN"),
                ("A", "debt_to_assets", -1, "UNKNOWN"),
                ("A", "debt_to_assets", 60, "PASS"),
                ("C", "rd", None, "UNKNOWN"),
                ("C", "rd", 5, "PASS"),
                ("D", "grossprofit_margin", -10, "FAIL"),
                ("D", "grossprofit_margin", 20, "PASS"),
                ("E", "ocf_to_or", 0, "FAIL"),
                ("E", "ocf_to_or", .05, "PASS")):
            with self.subTest(group=group, value=repr(value)):
                single, batch = self.batch(group, field, value)
                self.assertEqual(batch["errors"], [])
                row = batch["summary"][0]
                self.assertEqual(single["Q5_安全垫"]["state"], state)
                self.assertEqual(row["q5_state"], state)
                self.assertTrue(row["q5_required"])
                self.assertEqual(row["screening_contract"], "q5-corrective-v1")
                expected = state == "PASS"
                self.assertEqual(batch["meta"]["passed"], int(expected))
                self.assertEqual(len(batch["details_pass"]), int(expected))
                self.assertEqual(row["verdict"], "PASS" if expected else "REJECT")

    def test_financial_group_retains_eligibility_but_discloses_uncovered(self):
        single, batch = self.batch("B", "debt_to_assets", 30)
        safety = single["Q5_安全垫"]
        self.assertEqual(safety["state"], "UNKNOWN")
        self.assertFalse(safety["required"])
        self.assertTrue(single["pass"])
        row = batch["summary"][0]
        self.assertEqual(row["q5_state"], "UNKNOWN")
        self.assertFalse(row["q5_required"])
        self.assertTrue(any("Q5_UNCOVERED" in w for w in row["warnings"]))
        self.assertEqual(batch["details_pass"][0]["full"]["Q5_安全垫"], safety)


if __name__ == "__main__":
    unittest.main()