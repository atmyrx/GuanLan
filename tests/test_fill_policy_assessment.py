"""Policy adapter contracts; no network, main import or ledger writes."""
import copy
import unittest
from datetime import datetime, timedelta, timezone
from fill_policy import assess_policy

NOW = datetime(2026, 11, 2, 10, tzinfo=timezone(timedelta(hours=8)))

class FillPolicyAssessment(unittest.TestCase):
    def fixture(self):
        return {"symbol": "600000", "side": "buy",
                "executed_at": "2026-10-30T09:35:00+08:00",
                "price": "10", "shares": 100}

    def test_missing_assessor_is_unknown_not_compliant(self):
        result = assess_policy(self.fixture(), assessor=None, now=NOW)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertFalse(result["complete"])
        self.assertFalse(result["trade_time_verified"])

    def test_existing_gate_rejection_is_preserved_with_scope(self):
        rejection = {"status": "rejected", "gate": "pre_trade_risk",
                     "message": "synthetic rejection", "calc": {"risk_limit": 200}}
        result = assess_policy(
            self.fixture(), assessor=lambda fill: rejection, now=NOW)
        self.assertEqual(result["state"], "FAIL")
        self.assertEqual(result["gate_result"], rejection)
        self.assertFalse(result["complete"])
        self.assertEqual(result["scope"], "existing_gate_first_result")
        self.assertEqual(result["assessment_as_of"], NOW.isoformat(timespec="seconds"))
        self.assertFalse(result["trade_time_verified"])

    def test_gate_pass_is_not_complete_compliance_certification(self):
        result = assess_policy(
            self.fixture(), assessor=lambda fill: None, now=NOW)
        self.assertEqual(result["state"], "PASS")
        self.assertFalse(result["complete"])
        self.assertFalse(result["trade_time_verified"])
        self.assertEqual(result["scope"], "existing_gate_first_result")

    def test_errors_and_malformed_results_remain_unknown(self):
        def broken(fill):
            raise RuntimeError("synthetic-sensitive-error")
        for assessor in (broken, lambda fill: True,
                         lambda fill: {"status": "success"},
                         lambda fill: {"status": "error", "message": "synthetic"}):
            with self.subTest(assessor=assessor):
                result = assess_policy(self.fixture(), assessor=assessor, now=NOW)
                self.assertEqual(result["state"], "UNKNOWN")
                self.assertFalse(result["complete"])
                self.assertNotIn("synthetic-sensitive-error", str(result))

    def test_assessor_cannot_mutate_fill_or_retained_result(self):
        fill = self.fixture()
        before = copy.deepcopy(fill)
        rejection = {"status": "rejected", "gate": "market_regime",
                     "calc": {"source": "synthetic"}}
        def assessor(argument):
            argument["shares"] = 999
            return rejection
        result = assess_policy(fill, assessor=assessor, now=NOW)
        rejection["calc"]["source"] = "changed"
        self.assertEqual(fill, before)
        self.assertEqual(result["gate_result"]["calc"]["source"], "synthetic")

    def test_naive_clock_is_rejected_before_assessment(self):
        with self.assertRaises(ValueError):
            assess_policy(self.fixture(), assessor=None,
                          now=datetime(2026, 11, 2, 10))

if __name__ == "__main__":
    unittest.main()