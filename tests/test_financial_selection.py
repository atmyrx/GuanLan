"""Financial disclosure selection: actual functions, synthetic observations."""
import unittest
from datetime import datetime
from pathlib import Path

from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class FinancialSelectionTests(unittest.TestCase):
    def setUp(self):
        self.ns = {"datetime": datetime}
        functions_from(BASE / "gl_screening.py", ["_select_latest_fina_v2"], self.ns)
        functions_from(
            BASE / "fina_check.py", ["required_min_report_period"], self.ns)

    def select(self, rows):
        return self.ns["_select_latest_fina_v2"](rows, "20261116")

    def annual(self, year=2025, roe=12):
        return {
            "end_date": "%d1231" % year,
            "ann_date": "%d0420" % (year + 1),
            "roe": roe,
        }

    def quarterly(self, **changes):
        row = {
            "end_date": "20260930", "ann_date": "20261028",
            "roe": 3, "roe_yearly": 12,
        }
        row.update(changes)
        return row

    def test_latest_quarter_uses_annualized_not_ytd(self):
        result = self.select([self.annual(), self.quarterly()])
        self.assertEqual(result["fina_period"], "20260930")
        self.assertEqual(result["roe_used"], 12)
        self.assertEqual(result["roe_mode"], "annualized")

    def test_annual_uses_annual_roe(self):
        result = self.select([self.annual()])
        self.assertEqual(result["roe_used"], 12)
        self.assertEqual(result["roe_mode"], "annual")

    def test_same_day_and_future_announcements_excluded(self):
        for day in ("20261116", "20261117"):
            with self.subTest(day=day):
                result = self.select([
                    self.annual(), self.quarterly(ann_date=day)])
                self.assertEqual(result["fina_period"], "20251231")
                self.assertIsNone(self.select([self.quarterly(ann_date=day)]))

    def test_invalid_dates_or_structure_are_not_used(self):
        for row in (
            self.quarterly(ann_date="20260230"),
            self.quarterly(end_date="20260931"),
            self.quarterly(ann_date="20260901"),
            self.quarterly(ann_date=None),
            self.quarterly(end_date="20260831"),
            None,
        ):
            with self.subTest(row=row):
                self.assertIsNone(self.select([row]))

    def test_conflicting_same_date_versions_are_unknown(self):
        self.assertIsNone(self.select([
            self.quarterly(), self.quarterly(roe_yearly=15)]))

    def test_latest_announced_revision_selected_regardless_of_order(self):
        revised = self.quarterly(ann_date="20261101", roe_yearly=15)
        for rows in ([revised, self.quarterly()],
                     [self.quarterly(), revised]):
            self.assertEqual(self.select(rows)["roe_used"], 15)

    def test_invalid_annualized_roe_falls_back_with_provenance(self):
        for value in (None, True, float("nan"), float("inf"), "bad"):
            with self.subTest(value=repr(value)):
                result = self.select([
                    self.annual(), self.quarterly(roe_yearly=value)])
                self.assertEqual(result["roe_used"], 12)
                self.assertEqual(result["roe_mode"], "annual_fallback")
                self.assertEqual(result["roe_fallback_period"], "20251231")

    def test_fallback_older_than_two_calendar_years_not_used(self):
        result = self.select([
            self.annual(year=2023), self.quarterly(roe_yearly=None)])
        self.assertIsNone(result["roe_used"])
        self.assertEqual(result["roe_mode"], "unknown")

    def test_zero_and_negative_roe_are_observations_not_missing(self):
        for value in (0, -5):
            with self.subTest(value=value):
                result = self.select([
                    self.annual(), self.quarterly(roe_yearly=value)])
                self.assertEqual(result["roe_used"], value)
                self.assertEqual(result["roe_mode"], "annualized")

    def test_input_not_mutated(self):
        row = self.quarterly()
        before = dict(row)
        self.select([row])
        self.assertEqual(row, before)

    def test_disclosure_calendar_boundaries(self):
        cases = (
            ("20260101", "20250930"), ("20260430", "20250930"),
            ("20260501", "20260331"), ("20260831", "20260331"),
            ("20260901", "20260630"), ("20261031", "20260630"),
            ("20261101", "20260930"), ("20261231", "20260930"),
            ("20270101", "20260930"),
        )
        for day, expected in cases:
            with self.subTest(day=day):
                self.assertEqual(
                    self.ns["required_min_report_period"](day), expected)


if __name__ == "__main__":
    unittest.main()