"""Exercise opt-in bank policy and K-line cleanup in temporary trees."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from bank_provision import evaluate
from kline_archive import ARCHIVE, archive_pair, cleanup, read


class BankPolicyAndCleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def bank_row(self, **overrides):
        row = dict(symbol="600000", report_period="20260930",
                   disclosed_on="20261029", scope="consolidated",
                   metric="loan_loss_provision_coverage_pct", value_pct=150,
                   source_url="https://static.cninfo.com.cn/fixture.pdf")
        row.update(overrides)
        return row

    def bank(self):
        return evaluate(self.root, "600000", "20260930", as_of="20261122")

    def test_no_inferred_threshold_and_per_bank_threshold(self):
        disclosures = "bank_provision_disclosures.json"
        self.write(disclosures, [self.bank_row()])
        self.assertEqual(self.bank()["state"], "UNKNOWN")
        self.assertEqual(self.bank()["value_pct"], 150)
        self.write("bank_provision_policy.json", {"600000": 150})
        self.assertEqual(self.bank()["state"], "PASS")
        self.write(disclosures, [self.bank_row(value_pct=149.99)])
        self.assertEqual(self.bank()["state"], "FAIL")

    def test_conflicts_prior_period_and_unavailable_disclosures_are_unknown(self):
        self.write("bank_provision_policy.json", {"600000": 150})
        for rows in (
            [self.bank_row(), self.bank_row(value_pct=170)],
            [self.bank_row(disclosed_on="20261122")],
            [self.bank_row(report_period="20260630")],
            [self.bank_row(metric="loan_provision_ratio_pct")],
            [self.bank_row(scope="parent")],
            [self.bank_row(source_url="https://static.cninfo.com.cn.example/fixture")],
            [self.bank_row(value_pct=True)],
        ):
            with self.subTest(rows=rows):
                self.write("bank_provision_disclosures.json", rows)
                result = self.bank()
                self.assertTrue(result["configured"])
                self.assertEqual(result["state"], "UNKNOWN")
                self.assertIsNone(result["value_pct"])

    def make_history(self):
        start = date(2026, 1, 1)
        for i in range(61):
            d = (start + timedelta(days=i)).strftime("%Y%m%d")
            for kind in ("daily", "adj"):
                self.write(f"kline_{kind}_{d}.json", {"_meta": {"trade_date": d}})
        return "20260101"

    def test_interrupted_cleanup_keeps_readback_and_can_resume(self):
        d = self.make_history()
        daily = self.root / f"kline_daily_{d}.json"
        adjunct = self.root / f"kline_adj_{d}.json"
        original_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if path == adjunct:
                raise OSError("simulated interruption")
            return original_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", unlink), self.assertRaises(OSError):
            cleanup(self.root, 60)
        self.assertFalse(daily.exists())
        self.assertTrue(adjunct.exists())
        self.assertEqual(read(self.root, d, "daily")["_meta"]["trade_date"], d)
        self.assertEqual(cleanup(self.root, 60)["removed"], [adjunct.name])
        self.assertEqual(cleanup(self.root, 60)["removed"], [])
        self.assertEqual(len(list(self.root.glob("kline_daily_*.json"))), 60)
        self.assertTrue((self.root / ARCHIVE / f"{d}.zip").is_file())

    def test_conflicting_archive_does_not_remove_raw_data(self):
        d = self.make_history()
        archive_pair(self.root, d)
        daily = self.write(f"kline_daily_{d}.json",
                           {"_meta": {"trade_date": d}, "revision": 1})
        adjunct = self.root / f"kline_adj_{d}.json"
        before = (daily.read_bytes(), adjunct.read_bytes())
        with self.assertRaises(ValueError):
            cleanup(self.root, 60)
        self.assertEqual((daily.read_bytes(), adjunct.read_bytes()), before)