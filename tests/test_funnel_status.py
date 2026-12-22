"""Funnel subprocess business-status contracts."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class FunnelStatus(unittest.TestCase):
    def run_fixture(self, name, payload):
        ns = {"sys": sys, "os": os, "json": json,
              "subprocess": subprocess, "BASE": BASE, "STEP_TIMEOUT": 1}
        functions_from(BASE / "funnel_daily.py", ["run_step"], ns)
        completed = SimpleNamespace(
            returncode=0, stdout=json.dumps(payload), stderr="")
        with patch("subprocess.run", return_value=completed):
            return ns["run_step"](name, "20261016")

    def test_zero_exit_business_failure_is_failure(self):
        cases = [
            ("market_snapshot.py", {
                "snapshot_20261016": {"status": "fail", "reason": "API empty"},
                "delisted": {"status": "ok"},
                "watermark": {"pulled_dates": []}}),
            ("kline_snapshot.py", {
                "ok": 0, "skip": 0, "fail": 1,
                "fails": [{"date": "20261016", "reason": "daily empty"}]}),
        ]
        for name, payload in cases:
            with self.subTest(script=name):
                result = self.run_fixture(name, payload)
                self.assertIs(result["ok"], False, result)

    def test_explicit_success_reports_pass(self):
        cases = [
            ("market_snapshot.py", {
                "snapshot_20261016": {"status": "ok", "rows": 5000},
                "delisted": {"status": "ok"},
                "watermark": {"pulled_dates": ["20261016"]}}),
            ("kline_snapshot.py", {
                "ok": 1, "skip": 0, "fail": 0, "fails": []}),
            ("market_filter.py", {"status": "ok", "kept": 100}),
            ("tech_check.py", {"status": "ok", "passed": 20}),
        ]
        for name, payload in cases:
            with self.subTest(script=name):
                self.assertIs(self.run_fixture(name, payload)["ok"], True)


if __name__ == "__main__":
    unittest.main()