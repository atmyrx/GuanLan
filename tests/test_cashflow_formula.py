"""Financial semantics, not just response-schema tests."""
import unittest
from datetime import datetime
from pathlib import Path
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class CashflowFormulaTests(unittest.TestCase):
    def setUp(self):
        self.ns = {
            "datetime": datetime,
            "ROE_MIN": 8, "DEBT_MAX": 60, "OCF_NP_MIN": .5}
        functions_from(BASE / "fina_check.py",
                       ["required_min_report_period", "judge"], self.ns)
        self.rows = [
            {"end_date": period, "ann_date": announced, "roe": 10,
             "debt_to_assets": 40, "op_of_gr": 100,
             "netprofit_margin": 10}
            for period, announced in (
                ("20260630", "20260801"),
                ("20251231", "20260331"),
                ("20241231", "20250331"))]
        self.cash = {
            "end_date": "20260630", "ann_date": "20260801",
            "f_ann_date": "20260801", "report_type": "1",
            "n_cashflow_act": 20, "net_profit": 100}

    def evaluate(self, cash):
        return self.ns["judge"](
            self.rows, False, as_of="20261019", cashflow_rows=cash)

    def test_missing_previous_year_annual_is_pending_after_deadline(self):
        self.rows = [
            self.rows[0],
            dict(self.rows[1], end_date="20241231", ann_date="20250331"),
            dict(self.rows[2], end_date="20231231", ann_date="20240331"),
        ]
        result = self.evaluate([dict(self.cash, n_cashflow_act=80)])
        self.assertEqual(result["verdict"], "pending")
        self.assertIn("20251231", result["reason"])
    def test_profitable_company_with_poor_cashflow_fails(self):
        result = self.evaluate([self.cash])
        self.assertEqual(result["verdict"], "fail")
        self.assertFalse(result["q3"]["pass"])
        self.assertAlmostEqual(result["q3"]["ratio"], .2)

    def test_same_statement_cashflow_ratio_passes(self):
        result = self.evaluate([dict(self.cash, n_cashflow_act=80)])
        self.assertEqual(result["verdict"], "pass")
        self.assertAlmostEqual(result["q3"]["ratio"], .8)
        self.assertEqual(result["q3"]["source"], "cashflow")

    def test_operating_profit_is_never_cashflow_fallback(self):
        self.assertEqual(self.evaluate([])["verdict"], "pending")

    def test_wrong_period_cannot_supply_cashflow(self):
        self.assertEqual(self.evaluate([
            dict(self.cash, end_date="20251231")])["verdict"], "pending")

    def test_actual_announcement_on_target_day_is_excluded(self):
        self.assertEqual(self.evaluate([
            dict(self.cash, f_ann_date="20261019")])["verdict"], "pending")

    def test_same_date_conflicting_amounts_are_not_arbitrarily_selected(self):
        self.assertEqual(self.evaluate([
            self.cash, dict(self.cash, n_cashflow_act=80)
        ])["verdict"], "pending")

    def test_nonpositive_profit_cannot_pass_via_negative_ratio(self):
        result = self.evaluate([
            dict(self.cash, n_cashflow_act=-80, net_profit=-100)])
        self.assertEqual(result["verdict"], "fail")
        self.assertFalse(result["q3"]["pass"])

    def income(self, **changes):
        row = dict(self.cash, n_income=100, n_income_attr_p=70,
                   ts_code="601000.SH")
        row.pop("net_profit")
        row.pop("n_cashflow_act")
        row.update(changes)
        return row

    def with_income(self, income, **changes):
        cash = dict(self.cash, ts_code="601000.SH",
                    n_cashflow_act=80, net_profit=None)
        cash.update(changes)
        return self.ns["judge"](
            self.rows, False, as_of="20261019",
            cashflow_rows=[cash], income_rows=income)

    def test_matched_consolidated_income_supplies_missing_total_profit(self):
        result = self.with_income([self.income()])
        self.assertEqual(result["verdict"], "pass")
        self.assertAlmostEqual(result["q3"]["ratio"], .8)
        self.assertEqual(result["q3"]["profit_source"], "income.n_income")

    def test_income_must_match_symbol_period_and_both_announcement_dates(self):
        for changes in (
                {"ts_code": "600000.SH"}, {"end_date": "20251231"},
                {"ann_date": "20260802"}, {"f_ann_date": "20260802"},
                {"report_type": "2"}):
            with self.subTest(changes=changes):
                self.assertEqual(
                    self.with_income([self.income(**changes)])["verdict"],
                    "pending")

    def test_attributable_profit_never_substitutes_for_total_profit(self):
        self.assertEqual(
            self.with_income([self.income(n_income=None)])["verdict"],
            "pending")

    def test_conflicting_income_amounts_remain_pending(self):
        self.assertEqual(
            self.with_income([self.income(), self.income(n_income=120)])[
                "verdict"], "pending")

    def test_zero_and_negative_observed_profit_are_not_replaced(self):
        for value in (0, -100):
            with self.subTest(value=value):
                result = self.with_income([self.income()], net_profit=value)
                self.assertEqual(result["verdict"], "fail")

    def test_duplicate_income_metadata_does_not_change_amount(self):
        result = self.with_income([
            self.income(update_flag="0"), self.income(update_flag="1")])
        self.assertEqual(result["verdict"], "pass")
if __name__ == "__main__":
    unittest.main()