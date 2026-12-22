"""Financial cache integration; synthetic files, no network."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class FinalFinancialCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.day = "20261019"
        (self.root / ("screened_" + self.day + "_circ80.json")).write_text(
            json.dumps({"items": [{"ts_code": "600000.SH"}]}),
            encoding="utf-8")
        fields = [
            "ts_code", "ann_date", "end_date", "roe",
            "debt_to_assets", "op_of_gr", "netprofit_margin"]
        self.fetch = Mock(return_value={
            "fields": fields,
            "items": [["600000.SH", "20260801", "20260630", 10, 40, 10, 10]]})
        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 10, 19, 19, 30, tzinfo=tz)
        self.api = Mock(return_value={
            "fields": [
                "ts_code", "ann_date", "f_ann_date", "end_date",
                "report_type", "n_cashflow_act", "net_profit"],
            "items": [["600000.SH", "20260801", "20260801",
                       "20260630", "1", 80, 100]]})
        self.ns = {
            "sys": sys, "json": json, "datetime": FixedDatetime,
            "DATA_DIR": self.root, "FIN_SET": set(), "PACING": 0,
            "time": SimpleNamespace(time=lambda: 0, sleep=lambda _: None),
            "_get_api": lambda: self.api,
            "load_industry_map": lambda *a, **k: {},
            "fetch_fina": self.fetch,
            "judge": lambda *a, **k: {"verdict": "pass"}}
        functions_from(BASE / "fina_check.py",
                       ["_main_unlocked", "main"], self.ns)

    def run_main(self, *extra):
        code = 0
        with patch.object(sys, "argv", ["fina_check.py", self.day, *extra]):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                try:
                    self.ns["main"]()
                except SystemExit as exc:
                    code = exc.code
        return code, json.loads(output.getvalue())

    def export(self):
        return self.root / "fina_cashflow_v2" / (
            "fina_passed_" + self.day + ".jsonl")

    def test_old_cache_preserved_and_new_namespace_used(self):
        legacy = self.root / ("fina_passed_" + self.day + ".jsonl")
        legacy.write_bytes(b"legacy sentinel\n")
        code, report = self.run_main()
        self.assertEqual(code, 0)
        self.assertTrue(report["export_complete"])
        self.assertTrue(self.export().is_file())
        self.assertEqual(legacy.read_bytes(), b"legacy sentinel\n")
        row = json.loads(self.export().read_text(encoding="utf-8"))
        self.assertEqual(row["evaluation_as_of"], self.day)

    def test_checkpoint_repairs_missing_export_without_refetch(self):
        self.run_main()
        before = self.export().read_bytes()
        self.export().unlink()
        self.fetch.reset_mock()
        code, report = self.run_main()
        self.assertEqual(code, 0)
        self.assertTrue(report["export_complete"])
        self.assertEqual(self.export().read_bytes(), before)
        self.fetch.assert_not_called()

    def test_historical_rebuild_blocked_before_network_or_cache_creation(self):
        self.day = "20261018"
        code, report = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["error_code"],
                         "historical_financial_versions_unverified")
        self.fetch.assert_not_called()
        self.api.assert_not_called()
        self.assertFalse((self.root / "fina_cashflow_v2").exists())

    def test_api_failure_returns_nonzero_and_does_not_publish(self):
        self.fetch.return_value = None
        code, report = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "partial")
        self.assertFalse(report["export_complete"])
        self.assertFalse(self.export().exists())
        self.assertEqual(report["unresolved_codes"], ["600000.SH"])

    def source_pool(self, day, **meta):
        p = self.root / ("screened_" + day + "_circ80.json")
        p.write_text(json.dumps({
            "_meta": {"trade_date": day, **meta},
            "items": [{"ts_code": "600000.SH"}]}), encoding="utf-8")
        return p

    def test_previous_day_universe_evaluated_today(self):
        p = self.source_pool("20261018")
        before = p.read_bytes()
        code, report = self.run_main("--source-date", "20261018")
        self.assertEqual(code, 0)
        self.assertEqual(report["date"], self.day)
        self.assertEqual(report["source_pool_date"], "20261018")
        row = json.loads(self.export().read_text(encoding="utf-8"))
        self.assertEqual(row["evaluation_as_of"], self.day)
        self.assertEqual(row["source_pool_sha256"], report["source_pool_sha256"])
        self.assertEqual(p.read_bytes(), before)

    def test_future_source_rejected_before_api(self):
        with self.assertRaises(ValueError):
            self.run_main("--source-date", "20261020")
        self.fetch.assert_not_called()
        self.api.assert_not_called()

    def test_source_metadata_mismatch_rejected_before_api(self):
        self.source_pool("20261018", trade_date="20261017")
        with self.assertRaises(ValueError):
            self.run_main("--source-date", "20261018")
        self.fetch.assert_not_called()

    def test_changed_source_cannot_reuse_checkpoint(self):
        p = self.source_pool("20261018")
        self.run_main("--source-date", "20261018")
        before = self.export().read_bytes()
        p.write_bytes(p.read_bytes() + b"\n")
        self.fetch.reset_mock()
        with self.assertRaises(ValueError):
            self.run_main("--source-date", "20261018")
        self.fetch.assert_not_called()
        self.assertEqual(self.export().read_bytes(), before)

    def test_older_source_does_not_bypass_historical_guard(self):
        self.day = "20261018"
        code, report = self.run_main("--source-date", "20261017")
        self.assertEqual(code, 1)
        self.assertEqual(report["error_code"],
                         "historical_financial_versions_unverified")
        self.api.assert_not_called()

if __name__ == "__main__":
    unittest.main()