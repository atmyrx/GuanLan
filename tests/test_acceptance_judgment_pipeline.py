"""Harvest and settlement integration using synthetic local evidence."""
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from filelock import FileLock

BASE = Path(__file__).resolve().parents[1]

def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, BASE / filename)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result

class JudgmentPipelineAcceptance(unittest.TestCase):
    def test_harvest_settle_and_repeat_without_duplicate_rows(self):
        # Import before stdout capture: settlement configures its stdio streams.
        harvest = module("acceptance_harvest", "harvest_judgments.py")
        settle = module("acceptance_settle", "settle_results.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diary = root / "diary"
            diary.mkdir()
            data = root / "market_data"
            data.mkdir()
            (diary / "2026-10-16-10_00_00.txt").write_text(
                "〔JUDGE〕\n标的: 600000\n方向: up\n概率: 0.6\n"
                "窗口: 2026-10-16\n止损: 无\nstate: 盘后例行\n"
                "judgment_id: fixture:pipeline:1\n〔/JUDGE〕",
                encoding="utf-8")
            harvest.J_FILE = root / "judgments.jsonl"
            harvest.STATE_FILE = root / "harvest_state.json"
            harvest.DIARY_DIR = diary
            harvest.DATA_LOCK = FileLock(str(root / "guanlan.lock"))
            harvest.AGENT = "SYNTHETIC"
            harvest.MODEL_VERSION = "acceptance"
            def run(entry, *args):
                output = io.StringIO()
                with patch.object(sys, "argv", ["acceptance", *args]), redirect_stdout(output):
                    entry()
                return json.loads(output.getvalue())
            seed = b'{"_meta":"fixture"}\n\n'
            harvest.J_FILE.write_bytes(seed)
            (diary / "2026-10-16-10_01_00.txt").write_text(
                "〔JUDGE〕\nnot a judgment\n〔/JUDGE〕\n", encoding="utf-8")
            preview = run(harvest.main, "--dry-run")
            self.assertEqual((preview["rows_appended"], preview["rows_committed"],
                              preview["ledger_lines_before"], preview["ledger_lines_after"]),
                             (1, 0, 1, 1))
            self.assertEqual(harvest.J_FILE.read_bytes(), seed)
            self.assertFalse(harvest.STATE_FILE.exists())
            first = run(harvest.main)
            self.assertEqual((first["rows_appended"], first["rows_committed"],
                              first["ledger_lines_before"], first["ledger_lines_after"]),
                             (1, 1, 1, 2))
            self.assertEqual(first["malformed_count"], 1)
            self.assertEqual(first["malformed_skipped"], 1)
            self.assertEqual(len(first["malformed_samples"]), 1)
            self.assertTrue(first["warnings"])
            original = harvest.J_FILE.read_bytes()
            replay = run(harvest.main)
            self.assertEqual((replay["rows_appended"], replay["rows_committed"],
                              replay["ledger_lines_before"], replay["ledger_lines_after"]),
                             (0, 0, 2, 2))
            self.assertEqual(harvest.J_FILE.read_bytes(), original)
            (data / "kline_daily_20261016.json").write_text(json.dumps({
                "fields": ["ts_code", "close"],
                "items": [["600000.SH", 10]]}), encoding="utf-8")
            settle.J_FILE = harvest.J_FILE
            settle.R_FILE = root / "results.jsonl"
            settle.DATA_DIR = data
            def no_network(*args, **kwargs):
                raise AssertionError("network forbidden")
            with patch.object(settle, "_get_api", return_value=no_network):
                first = run(settle.main)
                self.assertEqual(first["settled_new"], 1, first)
                original = settle.R_FILE.read_bytes()
                rows = [json.loads(line) for line in original.splitlines()]
                self.assertEqual(rows[0]["judgment_id"], "fixture:pipeline:1")
                self.assertEqual(rows[0]["actual_direction"], "flat")
                self.assertEqual(run(settle.main)["settled_new"], 0)
                self.assertEqual(settle.R_FILE.read_bytes(), original)

if __name__ == "__main__":
    unittest.main()