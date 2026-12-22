"""Current-day financial refresh orchestration; no real child or network."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from filelock import FileLock
from ledger_io import atomic_write_json
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class FinancialRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.day = "20261116"

        class FixedDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 11, 16)

        self.folder = self.root / "fina_cashflow_v2"
        self.folder.mkdir()
        (self.root / ("tech_passed_" + self.day + ".json")).write_text(
            json.dumps({
                "_meta": {"trade_date": self.day, "stats": {"pass": 1}},
                "items": [{"ts_code": "600000.SH"}]}), encoding="utf-8")
        self.old_pool = self.folder / "fina_passed_20261019.jsonl"
        self.old_pool.write_text(json.dumps({
            "ts_code": "600000.SH", "verdict": "pass",
            "financial_policy": "cashflow-v2",
            "evaluation_as_of": "20261019",
            "announcement_policy": "ann_date strictly before target date"
        }) + "\n", encoding="utf-8")
        self.before = self.old_pool.read_bytes()
        self.ns = dict(
            sys=sys, json=json, os=os, subprocess=subprocess, time=time,
            date=FixedDate, datetime=datetime, BASE=BASE,
            DATA_DIR=self.root, atomic_write_json=atomic_write_json,
            run_step=Mock(return_value={"ok": True}),
            read_meta_count=lambda *args: 1)
        functions_from(BASE / "funnel_daily.py",
                       ["ensure_financial_refresh", "main"], self.ns)

    def run_main(self):
        with patch.object(sys, "argv", ["funnel_daily.py", self.day]):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.ns["main"]()
        return json.loads(output.getvalue())

    def test_started_once_then_launch_cooldown_and_status_persisted(self):
        with patch.object(subprocess, "Popen", return_value=Mock(pid=123)) as spawn:
            first = self.run_main()
            second = self.run_main()
        self.assertEqual(spawn.call_count, 1)
        self.assertTrue(first["financial_refresh"]["triggered"])
        self.assertEqual(second["financial_refresh"]["reason"], "launch_cooldown")
        artifact = json.loads(
            (self.root / ("final_pool_" + self.day + ".json")).read_text(
                encoding="utf-8"))
        self.assertEqual(
            artifact["_meta"]["financial_refresh"], second["financial_refresh"])
        self.assertEqual(self.old_pool.read_bytes(), self.before)

    def test_active_worker_prevents_spawn(self):
        with FileLock(str(self.root / ".fina_worker.lock"), timeout=0):
            with patch.object(subprocess, "Popen") as spawn:
                report = self.run_main()
        spawn.assert_not_called()
        self.assertEqual(report["financial_refresh"]["reason"], "worker_running")
        self.assertEqual(report["final"], 1)

    def test_spawn_failure_is_visible_and_old_pool_preserved(self):
        with patch.object(subprocess, "Popen", side_effect=OSError("synthetic")):
            report = self.run_main()
        self.assertEqual(report["financial_refresh"]["reason"], "spawn_failed")
        self.assertEqual(report["final"], 1)
        self.assertEqual(self.old_pool.read_bytes(), self.before)
        self.assertFalse((self.folder / ".fina_running").exists())

    def test_launcher_contention_does_not_spawn(self):
        with FileLock(str(self.folder / ".fina_launch.lock"), timeout=0):
            with patch.object(subprocess, "Popen") as spawn:
                report = self.run_main()
        spawn.assert_not_called()
        self.assertEqual(report["financial_refresh"]["reason"], "launcher_busy")


if __name__ == "__main__":
    unittest.main()