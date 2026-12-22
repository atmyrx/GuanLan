"""Production settlement identity integration; temporary synthetic ledgers."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class SettlementIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.jf, self.rf = root / "judgments.jsonl", root / "results.jsonl"
        self.ns = {
            "sys": sys, "json": json, "date": date, "datetime": datetime,
            "J_FILE": self.jf, "R_FILE": self.rf, "FLAT_BAND": .035,
            "_get_api": lambda: object(),
            "close_map": lambda api, day: (
                {"600000": 10 if day == "2020-01-01" else 11},
                "synthetic", day),
            "scan_stop_hit": lambda *a, **k: (None, None, 1),
            "judge": lambda *a: {
                "status": "settled", "actual_direction": "up", "hit": True},
        }
        functions_from(BASE / "settle_results.py",
                       ["load_jsonl", "_main_locked"], self.ns)

    def row(self, identity, **changes):
        value = {
            "judgment_id": identity, "symbol": "600000",
            "time_window_end": "2020-01-02", "model_version": "test",
            "timestamp": "2020-01-01T10:00:00",
            "agent": "test", "direction": "up", "probability": .7}
        value.update(changes)
        return value

    def write_judgments(self, rows):
        self.jf.write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def run_settlement(self):
        with patch.object(sys, "argv", ["settle_results.py"]):
            with contextlib.redirect_stdout(io.StringIO()) as captured:
                self.ns["_main_locked"]()
        return json.loads(captured.getvalue())

    def results(self):
        return [json.loads(line) for line in
                self.rf.read_text(encoding="utf-8").splitlines()]

    def test_independent_ids_each_get_a_result(self):
        self.write_judgments([self.row("one"), self.row("two")])
        report = self.run_settlement()
        self.assertEqual(report["settled_new"], 2)
        self.assertEqual(
            {r["judgment_id"] for r in self.results()}, {"one", "two"})

    def test_repeated_settlement_preserves_bytes(self):
        self.write_judgments([self.row("one"), self.row("two")])
        self.run_settlement()
        before = self.rf.read_bytes()
        report = self.run_settlement()
        self.assertEqual(report["due"], 0)
        self.assertEqual(self.rf.read_bytes(), before)

    def test_correction_gets_own_result_without_rewriting_parent(self):
        original = self.row("one")
        self.write_judgments([original])
        self.run_settlement()
        before = self.rf.read_bytes()
        self.write_judgments([
            original, self.row("two", corrects="one",
                               timestamp="2020-01-01T11:00:00")])
        report = self.run_settlement()
        self.assertEqual(report["settled_new"], 1)
        self.assertTrue(self.rf.read_bytes().startswith(before))
        self.assertEqual(
            [r["judgment_id"] for r in self.results()], ["one", "two"])


if __name__ == "__main__":
    unittest.main()