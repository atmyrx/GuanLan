"""Historical funnel source selection; filenames are not PIT evidence."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from ledger_io import atomic_write_json
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class FunnelHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.write("tech_passed_20261012.json", {
            "_meta": {"trade_date": "20261012", "stats": {"pass": 1}},
            "items": [{"ts_code": "600000.SH"}]})
        self.ns = dict(
            sys=sys, json=json, date=date, datetime=datetime,
            DATA_DIR=self.root, atomic_write_json=atomic_write_json,
            run_step=Mock(return_value={"ok": True}),
            read_meta_count=lambda *a: 1)
        functions_from(BASE/"funnel_daily.py",
                       ["ensure_financial_refresh", "main"], self.ns)

    def write(self, name, value):
        (self.root/name).write_text(json.dumps(value), encoding="utf-8")

    def run_main(self):
        with patch.object(sys, "argv", ["funnel_daily.py", "20261012"]):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.ns["main"]()
        return json.loads(output.getvalue())

    def test_uses_only_earlier_comparison_pool_and_nonfuture_financial_pool(self):
        self.write("final_pool_20261009.json", {"items": [{"code": "600000.SH"}]})
        self.write("final_pool_20261016.json", {"items": [{"code": "999999.SH"}]})
        folder = self.root / "fina_cashflow_v2"
        folder.mkdir()
        for day, code in (("20261009", "600000.SH"), ("20261016", "999999.SH")):
            (folder / ("fina_passed_" + day + ".jsonl")).write_text(
                json.dumps({
                    "ts_code": code, "verdict": "pass",
                    "financial_policy": "cashflow-v2",
                    "evaluation_as_of": day,
                    "announcement_policy": "ann_date strictly before target date"
                }) + "\n", encoding="utf-8")
        result = self.run_main()
        self.assertEqual(result["prev_pool"], "20261009")
        self.assertEqual(result["fina_source"], "fina_cashflow_v2/fina_passed_20261009.jsonl")
        self.assertEqual(result["final"], 1)
        self.assertEqual(result["diff"]["added_n"], 0)

    def test_financial_quality_bound_to_export_and_saved_for_viewer(self):
        from hashlib import sha256

        folder = self.root / "fina_cashflow_v2"
        folder.mkdir()
        day = "20261009"
        source = f"fina_cashflow_v2/fina_passed_{day}.jsonl"
        export = self.root / source
        export.write_text(json.dumps({
            "ts_code": "600000.SH", "verdict": "pass",
            "financial_policy": "cashflow-v2", "evaluation_as_of": day,
            "announcement_policy": "ann_date strictly before target date"
        }) + "\n", encoding="utf-8")
        summary = {
            "status": "ok_with_warnings", "date": day, "export_complete": True,
            "export_file": source, "export_sha256": sha256(export.read_bytes()).hexdigest(),
            "unresolved_codes": [], "pool": 4,
            "final_counts": {"pass": 1, "fail": 1, "pending": 1, "api_empty": 1},
            "pending_reasons": {"version conflict": 1},
        }
        summary_path = f"fina_cashflow_v2/fina_summary_{day}.json"
        self.write(summary_path, summary)
        result = self.run_main()
        quality = result["financial_quality"]
        self.assertEqual(quality["status"], "verified")
        self.assertEqual(quality["decided_coverage"], 0.5)
        self.assertEqual(quality["pending_reasons"], {"version conflict": 1})

        viewer = dict(sys=sys, json=json, DATA_DIR=self.root)
        functions_from(BASE / "pool_show.py", ["main"], viewer)

        def view():
            with patch.object(sys, "argv", ["pool_show.py", "20261012"]):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    viewer["main"]()
            return json.loads(output.getvalue())

        summary["export_sha256"] = "0" * 64
        self.write(summary_path, summary)
        # A later summary must not override a previously saved snapshot.
        self.assertEqual(view()["meta"]["financial_quality"], quality)
        mismatched = self.run_main()
        self.assertEqual(mismatched["financial_quality"]["status"], "unknown")
        self.assertEqual(mismatched["final"], result["final"])

        target = "final_pool_20261012.json"
        old = json.loads((self.root / target).read_text(encoding="utf-8"))
        del old["_meta"]["financial_quality"]
        self.write(target, old)
        self.assertEqual(view()["meta"]["financial_quality"], {
            "status": "unknown", "reason": "artifact_quality_missing"})
    def test_old_formula_pool_is_not_a_fallback(self):
        (self.root / "fina_passed_20261009.jsonl").write_text(
            '{"ts_code":"600000.SH","verdict":"pass"}\n', encoding="utf-8")
        target = self.root / "final_pool_20261012.json"
        target.write_bytes(b'{"sentinel":"keep"}')
        with self.assertRaises(ValueError):
            self.run_main()
        self.assertEqual(target.read_bytes(), b'{"sentinel":"keep"}')

    def test_missing_nonfuture_financial_source_fails_without_replacing_pool(self):
        target = self.root/"final_pool_20261012.json"
        target.write_bytes(b'{"sentinel":"keep"}')
        with self.assertRaises((ValueError, SystemExit)):
            self.run_main()
        self.assertEqual(target.read_bytes(), b'{"sentinel":"keep"}')

if __name__ == "__main__":
    unittest.main()