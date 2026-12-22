"""K-line snapshot integrity; temporary files and synthetic API only."""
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

class KlineSnapshotIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ns = dict(
            json=json, sys=sys, datetime=datetime,
            DATA_DIR=self.root, PACING=0,
            FIELDS_DAILY="ts_code,close,vol",
            FIELDS_ADJ="ts_code,adj_factor",
            time=SimpleNamespace(sleep=lambda *a: None))
        functions_from(BASE/"kline_snapshot.py",
                       ["pull_one", "snapshot_kline"], self.ns)
        self.daily = {"fields": ["ts_code", "close", "vol"],
                      "items": [["600000.SH", 10, 1000]]}
        self.adj = {"fields": ["ts_code", "adj_factor"],
                    "items": [["600000.SH", 1.2]]}

    def test_empty_adjustment_fails_without_creating_snapshots(self):
        api = Mock(side_effect=[
            self.daily, {"fields": ["ts_code", "adj_factor"], "items": []}])
        result = self.ns["snapshot_kline"]("20261016", api)
        self.assertEqual(result["status"], "fail", result)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_corrupt_existing_pair_is_not_skipped(self):
        paths = [self.root/f"kline_{kind}_20261016.json"
                 for kind in ("daily", "adj")]
        for path in paths:
            path.write_bytes(b"{INVALID")
        api = Mock(side_effect=AssertionError("do not silently repair cache"))
        result = self.ns["snapshot_kline"]("20261016", api)
        self.assertEqual(result["status"], "fail", result)
        api.assert_not_called()
        for path in paths:
            self.assertEqual(path.read_bytes(), b"{INVALID")

    def test_valid_pair_is_saved_then_validated_before_skip(self):
        api = Mock(side_effect=[self.daily, self.adj])
        result = self.ns["snapshot_kline"]("20261016", api)
        self.assertEqual(result["status"], "ok", result)
        api.reset_mock()
        result = self.ns["snapshot_kline"]("20261016", api)
        self.assertEqual(result["status"], "skip", result)
        api.assert_not_called()

    def test_cli_business_failure_exits_nonzero_without_advancing_state(self):
        save = Mock()
        ns = dict(
            sys=sys, json=json,
            _get_api=lambda: Mock(),
            load_state=lambda: {"pulled_dates": []},
            save_state=save,
            snapshot_kline=lambda *a: {"status": "fail", "reason": "synthetic"})
        functions_from(BASE/"kline_snapshot.py", ["main"], ns)
        with patch.object(sys, "argv", ["kline_snapshot.py", "20261016"]):
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    ns["main"]()
        self.assertNotEqual(caught.exception.code, 0)
        save.assert_not_called()

if __name__ == "__main__":
    unittest.main()