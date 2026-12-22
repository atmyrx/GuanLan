"""Q5 regression contracts: actual functions, synthetic inputs, no network/ledger."""
import ast
import math
import unittest
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def load_functions(names, namespace):
    tree = ast.parse((BASE / "gl_screening.py").read_text(encoding="utf-8-sig"))
    nodes = [node for node in tree.body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    if {node.name for node in nodes} != set(names):
        raise AssertionError("function definitions missing")
    exec(compile(ast.Module(body=nodes, type_ignores=[]),
                 str(BASE / "gl_screening.py"), "exec"), namespace)
    return namespace


class Q5SafetyContract(unittest.TestCase):
    def screen(self, group, field, value, *, rsi=50, batch=False, industry="fixture"):
        fina = {"roe": 20, "roe_used": 20, "fina_period": "20260930",
                "roe_mode": "annualized", "or_yoy": 20, "debt_to_assets": 30,
                "grossprofit_margin": 40, "ocf_to_or": .1}
        if field != "rd":
            fina[field] = value
        namespace = {
            "datetime": datetime,
            "_generate_fv_hash": lambda: "[fv:fixture]",
            "_get_daily_basic": lambda s: {
                "pe_ttm": 10, "pb": .8, "total_mv": 2000000,
                "close": 10, "dv_ratio": 4},
            "_get_industry": lambda s: industry,
            "INDUSTRY_STYLE_MAP": {industry: group},
            "STYLE_NAMES": {group: "fixture"},
            "_get_fina_indicator_v4": lambda s: fina,
            "_get_rd_ratio": lambda s: value,
            "_get_valuation_percentile": lambda *a: {
                "data_points": 300, "pe_ttm": {"percentile": 20},
                "pb": {"percentile": 20}},
            "get_kline_with_indicators": lambda *a, **k: {
                "latest": {"RSI": rsi, "MA5": 11, "MA20": 10,
                           "MA60": 9, "MACD柱": .1, "BOLL上": 12},
                "summary": {"均线排列": "多头排列"}},
        }
        load_functions(["stock_screen", "batch_screen"], namespace)
        if batch:
            return namespace["batch_screen"](["600000"], with_flow=False)
        return namespace["stock_screen"]("600000")

    def test_roe_missing_or_invalid_is_unknown_but_real_zero_and_negative_fail(self):
        for value in (None, True, float("nan"), float("inf"), "invalid", 0, -1):
            with self.subTest(value=repr(value)):
                result = self.screen("D", "roe_used", value)
                known = type(value) is int
                self.assertEqual(result["details"]["ROE"], value if known else None)
                self.assertEqual(result["Q2_能赚钱"]["state"],
                                 "FAIL" if known else "UNKNOWN")
                self.assertEqual("ROE" in result["missing_financial_inputs"], not known)
                self.assertEqual(result["verdict"], "REJECT")

    def test_growth_missing_does_not_become_zero_in_q2_or_peg(self):
        for value in (None, 0, -1):
            with self.subTest(value=value):
                result = self.screen("C", "or_yoy", value)
                self.assertEqual(result["details"]["or_yoy"], value)
                self.assertEqual(result["Q2_能赚钱"]["state"],
                                 "UNKNOWN" if value is None else "FAIL")
                valuation = result["Q3_价格合理"]
                self.assertFalse(valuation["pass"])
                self.assertNotIn("PEG", valuation["details"])
                self.assertIn("缺失" if value is None else f"{float(value)}%",
                              valuation["reasons"][0])
        self.assertTrue(self.screen("C", "or_yoy", 15)["pass"])
        self.assertTrue(self.screen("D", "or_yoy", None)["pass"])

    def test_batch_keeps_missing_fields_even_when_overbought(self):
        result = self.screen("D", "roe_used", None, rsi=70, batch=True)
        self.assertEqual(result["meta"]["errors"], 0)
        row, = result["summary"]
        self.assertEqual(row["verdict"], "REJECT")
        self.assertEqual(row["q2_state"], "UNKNOWN")
        self.assertIsNone(row["roe"])
        self.assertEqual(row["missing_financial_inputs"], ["ROE"])
        self.assertIn("超买", row["rejected_by"][0])

    def test_bank_metric_applicability_does_not_certify_financial_safety(self):
        for industry in ("银行", "证券", "保险", "多元金融", "fixture"):
            with self.subTest(industry=industry):
                report = self.screen("B", "roe_used", 20, batch=True, industry=industry)
                row, = report["summary"]
                safety = report["details_pass"][0]["full"]["Q5_安全垫"]
                expected = "NOT_APPLICABLE" if industry in ("证券", "保险") else "UNKNOWN"
                self.assertEqual(row["bank_provision_check"], safety["bank_provision_check"])
                self.assertEqual(row["bank_provision_check"]["state"], expected)
                self.assertIsNone(row["bank_provision_check"]["value_pct"])
                self.assertEqual(row["q5_state"], "UNKNOWN")
                self.assertFalse(row["q5_verified_pass"])
                self.assertEqual(row["q5_coverage_status"], "uncovered")
                self.assertEqual(row["screening_scope"], "research_only")
                self.assertIn("研究候选", row["reason"])
    def test_missing_or_invalid_required_values_never_pass(self):
        for group, field in (("A", "debt_to_assets"), ("C", "rd"),
                             ("D", "grossprofit_margin"), ("E", "ocf_to_or")):
            for value in (None, float("nan"), float("inf"),
                          float("-inf"), True, "not-a-number"):
                with self.subTest(group=group, value=repr(value)):
                    result = self.screen(group, field, value)
                    self.assertFalse(result["Q5_安全垫"]["pass"], result)
                    self.assertFalse(result["pass"], result)
                    self.assertEqual(result["verdict"], "REJECT", result)

    def test_known_bad_values_fail(self):
        for group, field, values in (
                ("A", "debt_to_assets", (60.01,)),
                ("C", "rd", (0, -1, 4.99)),
                ("D", "grossprofit_margin", (-10, 0, 19.99)),
                ("E", "ocf_to_or", (-.1, 0, .0499))):
            for value in values:
                with self.subTest(group=group, value=value):
                    result = self.screen(group, field, value)
                    self.assertFalse(result["Q5_安全垫"]["pass"], result)
                    self.assertFalse(result["pass"], result)

    def test_existing_thresholds_and_valid_zero_debt_preserved(self):
        for group, field, values in (
                ("A", "debt_to_assets", (0, 60)),
                ("C", "rd", (5, 10)),
                ("D", "grossprofit_margin", (20, 40)),
                ("E", "ocf_to_or", (.05, .1))):
            for value in values:
                with self.subTest(group=group, value=value):
                    result = self.screen(group, field, value)
                    self.assertTrue(result["Q5_安全垫"]["pass"], result)
                    self.assertTrue(result["pass"], result)


class ResearchExpenseInputContract(unittest.TestCase):
    def ratio(self, rd, revenue):
        namespace = {
            "_ts_code": lambda s: s + ".SH",
            "_tushare_api": lambda *a, **k: {
                "fields": ["end_date", "revenue", "rd_exp"],
                "items": [["20251231", revenue, rd]]}}
        load_functions(["_get_rd_ratio"], namespace)
        return namespace["_get_rd_ratio"]("600000")

    def test_missing_expense_is_not_reported_as_zero(self):
        self.assertIsNone(self.ratio(None, 100))

    def test_invalid_inputs_remain_unknown(self):
        for rd, revenue in ((True, 100), (5, True),
                            (float("nan"), 100), (5, float("inf")),
                            ("invalid", 100), (5, 0)):
            with self.subTest(rd=repr(rd), revenue=repr(revenue)):
                self.assertIsNone(self.ratio(rd, revenue))

    def test_observed_zero_and_original_percentage_are_preserved(self):
        self.assertEqual(self.ratio(0, 100), 0)
        self.assertEqual(self.ratio(5, 100), 5)


if __name__ == "__main__":
    unittest.main()