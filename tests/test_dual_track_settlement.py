"""Dual-track settlement and calibration, isolated from production."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filelock import FileLock

import calibration_monthly as calibration
import settle_results as settle


class DualTrackSettlementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.jf = self.root / "judgments.jsonl"
        self.rf = self.root / "results.jsonl"

    def write_rows(self, path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows),
                        encoding="utf-8")

    def judgment(self, key, symbol="600000.SH", **kwargs):
        row = {"judgment_id": key, "symbol": symbol,
               "timestamp": "2026-09-07T10:00:00+08:00",
               "time_window_end": "2026-09-17", "model_version": "fixture",
               "direction": "up", "probability": .7, "stop_loss": 9.6}
        row.update(kwargs)
        return row

    def result(self, key, **kwargs):
        row = {"judgment_id": key, "symbol": "600000.SH",
               "window_end": "2026-09-17", "model_version": "fixture",
               "actual_direction": "down", "actual_return": -.04,
               "close_price": 9.6, "judge_meta": {"source": "stop_scan(1d)"}}
        row.update(kwargs)
        return row

    def test_stop_hit_and_unknown_path_both_keep_horizon(self):
        self.write_rows(self.jf, [
            self.judgment("hit"),
            self.judgment("unknown", "600001.SH"),
            self.judgment("legacy"),
            self.judgment("reason", record_kind="action_rationale"),
            self.judgment("late", timing_class="retrospective_explanation"),
        ])
        self.write_rows(self.rf, [self.result("legacy")])
        legacy_bytes = self.rf.read_bytes()
        (self.root / "kline_daily_20260908.json").write_text(
            json.dumps({"fields": ["ts_code", "low"],
                        "items": [["600000.SH", 9.5]]}), encoding="utf-8")

        def close_map(api, day):
            price = 10 if day == "2026-09-07" else 10.6
            return {"600000.SH": price, "600001.SH": price}, "fixture", day

        def no_network(*args, **kwargs):
            raise AssertionError("network forbidden")

        def run():
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                settle._main_locked()
            return json.loads(stream.getvalue())

        with patch.multiple(settle, J_FILE=self.jf, R_FILE=self.rf,
                            DATA_DIR=self.root, close_map=close_map,
                            _get_api=lambda: no_network), \
             patch.object(sys, "argv", ["settle_results.py"]):
            receipt = run()
            after = self.rf.read_bytes()
            self.assertEqual(run()["settled_new"], 0)
        self.assertEqual(receipt["settled_new"], 2)
        self.assertEqual(receipt["path_coverage_unknown"], 1)
        self.assertTrue(after.startswith(legacy_bytes))
        self.assertEqual(self.rf.read_bytes(), after)
        rows = {row["judgment_id"]: row for row in map(json.loads, after.splitlines())}
        hit = rows["hit"]
        self.assertEqual((hit["horizon_direction"], hit["horizon_return"],
                          hit["actual_direction"], hit["actual_return"]),
                         ("up", .06, "down", -.04))
        self.assertEqual(hit["path_outcome"]["first_event"], "stop_hit")
        self.assertEqual(hit["path_outcome"]["stop_hit_day"], "2026-09-08")
        unknown = rows["unknown"]
        self.assertEqual(unknown["horizon_direction"], "up")
        self.assertEqual(unknown["path_outcome"]["first_event"], "coverage_unknown")
        self.assertIsNone(unknown["actual_direction"])

        report = calibration.calibration_report(
            self.root, FileLock(str(self.root / "guanlan.lock")), "2026-09")
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["matched_by_result_schema"], {"v2_horizon": 2, "legacy": 0})
        self.assertEqual(report["legacy_stop_excluded"], 1)
        self.assertEqual(report["stop_recovery"]["rate"], 1)
        self.assertEqual(report["brier"], .09)
        self.assertIsNone(report["murphy"])
        self.assertNotIn("reliability_curve", report)
        self.assertEqual(report["reviews"]["status"], "missing")
        self.assertEqual(self.rf.read_bytes(), after)

    def test_missing_stop_day_repaired_without_repricing_horizon(self):
        self.write_rows(self.jf, [self.judgment("recover", time_window_end="2026-09-09")])
        seed = b'{"_meta":"preserve"}\n\n'
        self.rf.write_bytes(seed)
        def quote(_api, day):
            price = 10 if day == "2026-09-07" else 10.6
            return {"600000.SH": price}, "fixture", day

        def run():
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                settle.main()
            return json.loads(output.getvalue())

        def only_row():
            raw = self.rf.read_bytes()
            self.assertTrue(raw.startswith(seed))
            rows = raw[len(seed):].splitlines()
            self.assertEqual(len(rows), 1)
            return json.loads(rows[0])

        with patch.multiple(settle, J_FILE=self.jf, R_FILE=self.rf,
                            DATA_DIR=self.root, close_map=quote,
                            _get_api=lambda: lambda *_: None), \
             patch.object(sys, "argv", ["settle_results.py"]):
            self.assertEqual(run()["settled_new"], 1)
            before = only_row()
            self.assertEqual(before["path_outcome"]["state"], "UNKNOWN")
            (self.root / "kline_daily_20260908.json").write_text(
                json.dumps({"fields": ["ts_code", "low"],
                            "items": [["600000.SH", 9.5]]}), encoding="utf-8")
            with patch.object(settle, "close_map", side_effect=AssertionError("do not reprice")):
                receipt = run()
                self.assertEqual(receipt["settled_new"], 0)
                self.assertEqual(receipt.get("path_recovered"), 1)
                after = only_row()
                self.assertEqual(after["path_outcome"]["stop_hit_day"], "2026-09-08")
                self.assertEqual(after["actual_return"], -.04)
                self.assertEqual({k: v for k, v in before.items() if k.startswith("horizon_")},
                                 {k: v for k, v in after.items() if k.startswith("horizon_")})
                final = self.rf.read_bytes()
                self.assertEqual(run().get("path_recovered", 0), 0)
                self.assertEqual(self.rf.read_bytes(), final)

    def test_bad_endpoint_snapshot_does_not_abort_other_settlements(self):
        self.write_rows(self.jf, [
            self.judgment("healthy", symbol="600000", stop_loss=None,
                          time_window_end="2026-09-08"),
            self.judgment("damaged", symbol="600000", stop_loss=None,
                          time_window_end="2026-09-09"),
        ])
        for day, price in (("20260907", 10), ("20260908", 11)):
            self.write_rows(self.root / f"kline_daily_{day}.json", [
                {"fields": ["ts_code", "close"], "items": [["600000.SH", price]]},
            ])
        damaged = self.root / "kline_daily_20260909.json"
        damaged.write_bytes(b'{"invalid":')
        output = io.StringIO()

        def no_network(*args, **kwargs):
            raise AssertionError("damaged snapshot must not fall back to the network")

        with patch.multiple(settle, J_FILE=self.jf, R_FILE=self.rf,
                            DATA_DIR=self.root, _get_api=lambda: no_network), \
             patch.object(sys, "argv", ["settle_results.py"]), \
             contextlib.redirect_stdout(output):
            settle.main()
        report = json.loads(output.getvalue())
        self.assertEqual(report["settled_new"], 1)
        skipped, = report["skipped"]
        self.assertEqual(skipped["window"], "2026-09-09")
        self.assertEqual(skipped.get("error_code"), "endpoint_data_invalid")
        row, = map(json.loads, self.rf.read_text(encoding="utf-8").splitlines())
        self.assertEqual(row["judgment_id"], "healthy")
        self.assertEqual(row["horizon_return"], .1)
        self.assertEqual(damaged.read_bytes(), b'{"invalid":')

    def test_murphy_identity_and_review_counts(self):
        self.write_rows(self.jf, [
            self.judgment(f"fixture:{i}", probability=.25 if i < 20 else .75)
            for i in range(40)])
        self.write_rows(self.rf, [
            self.result(f"fixture:{i}", actual_direction="up" if i % 5 else "down",
                        judge_meta={})
            for i in range(40)])
        self.write_rows(self.root / "reviews.jsonl", [
            {"position_id": "pos.real.fixture", "domain": "real",
             "quadrant": "lucky_violation", "recorded_at": "2026-09-19T12:00:00+08:00"},
            {"position_id": "pos.paper.fixture", "domain": "paper",
             "quadrant": None, "recorded_at": "2026-09-19T12:00:00+08:00"},
        ])
        report = calibration.build_report(self.jf, self.rf, "2026-09")
        m = report["murphy"]
        self.assertEqual(m["n"], 40)
        self.assertAlmostEqual(report["brier"], m["REL"] - m["RES"] + m["UNC"], places=4)
        self.assertEqual(report["reviews"]["counts"], {"lucky_violation": 1, "unclassified": 1})
        self.assertEqual(report["reviews"]["classified"], 1)

    def test_report_does_not_recover_pending_transaction(self):
        journal = self.root / ".ledger-recovery.json"
        journal.write_bytes(b"pending synthetic journal")
        result = calibration.calibration_report(
            self.root, FileLock(str(self.root / "guanlan.lock")))
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(journal.read_bytes(), b"pending synthetic journal")
        self.assertFalse(self.rf.exists())


if __name__ == "__main__":
    unittest.main()