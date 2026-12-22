"""Calibration ledger isolation; synthetic files only."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_pr_regressions import functions_from
from filelock import FileLock
from ledger_guard import recovered_access

BASE = Path(__file__).resolve().parents[1]


class CalibrationIsolation(unittest.TestCase):
    def report(self, judgments, results):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jf, rf = root / "j.jsonl", root / "r.jsonl"
            for path, rows in ((jf, judgments), (rf, results)):
                path.write_text("".join(json.dumps(r) + "\n" for r in rows),
                                encoding="utf-8")
            ns = {"json": json, "sys": sys, "J_FILE": jf, "R_FILE": rf,
                  "FileLock": FileLock, "recovered_access": recovered_access}
            functions_from(BASE / "calibration_monthly.py",
                           ["load", "latest_by_key", "month_filter",
                            "_main_locked", "build_report", "review_summary", "main"], ns)
            output = io.StringIO()
            with patch.object(sys, "argv", ["calibration_monthly.py", "2026-09"]):
                with contextlib.redirect_stdout(output):
                    ns["main"]()
            return json.loads(output.getvalue())

    def judgment(self, model, direction, probability, timestamp):
        return {"symbol": "600000", "time_window_end": "2026-09-30",
                "model_version": model, "direction": direction,
                "probability": probability, "timestamp": timestamp,
                "source": "test"}

    def test_real_and_paper_same_window_are_both_scored(self):
        js = [self.judgment("real-model", "up", .8, "2026-09-01T10:00:00"),
              self.judgment("paper-v0", "down", .7, "2026-09-01T11:00:00")]
        rs = [{"symbol": "600000", "window_end": "2026-09-30",
               "model_version": model, "actual_direction": "up",
               "timestamp": "2026-10-01T10:00:00"}
              for model in ("real-model", "paper-v0")]
        report = self.report(js, rs)
        self.assertEqual(report["matched"], 2)
        self.assertEqual(report["brier"], .265)

    def test_legacy_real_result_cannot_score_paper(self):
        js = [self.judgment("real-model", "up", .8, "2026-09-01T10:00:00"),
              self.judgment("paper-v0", "down", .7, "2026-09-01T11:00:00")]
        rs = [{"symbol": "600000", "window_end": "2026-09-30",
               "actual_direction": "up", "timestamp": "2026-10-01T10:00:00"}]
        report = self.report(js, rs)
        self.assertEqual(report["matched"], 1)
        self.assertEqual(report["brier"], .04)


if __name__ == "__main__":
    unittest.main()