"""Sector worker boundary contracts; no live IO."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class SectorDeadlineTests(unittest.TestCase):
    def fixture(self, stdout="{}", returncode=0, exception=None):
        runner = Mock(
            return_value=SimpleNamespace(
                stdout=stdout, stderr="PRIVATE_MARKER", returncode=returncode),
            side_effect=exception)
        ns = {
            "subprocess": SimpleNamespace(
                run=runner, TimeoutExpired=subprocess.TimeoutExpired),
            "sys": sys, "os": os, "json": json,
            "PLUGIN_DIR": str(BASE)}
        functions_from(BASE / "gl_datahub.py", ["get_sector_ranking"], ns)
        return ns["get_sector_ranking"], runner

    def test_success_preserved_and_worker_has_deadline(self):
        payload = {"涨幅前3": [], "跌幅前3": [], "数据源": "synthetic"}
        query, runner = self.fixture(json.dumps(payload))
        self.assertEqual(query(), payload)
        self.assertEqual(runner.call_args.kwargs["timeout"], 90)
        self.assertIn(
            "_sector_ranking_unbounded",
            runner.call_args.args[0][-1])
        self.assertIn(
            "setdefaulttimeout(10)",
            runner.call_args.args[0][-1])

    def test_timeout_is_explicit_and_not_a_ranking(self):
        query, _ = self.fixture(exception=subprocess.TimeoutExpired(
            "PRIVATE_MARKER", 90))
        result = query()
        self.assertEqual(result["error_code"], "sector_ranking_timeout")
        self.assertIs(result["coverage_complete"], False)
        self.assertNotIn("PRIVATE_MARKER", str(result))

    def test_invalid_or_failed_worker_does_not_look_successful(self):
        for text, code in (("invalid", 0), ("[]", 0), ("{}", 1)):
            with self.subTest(text=text, code=code):
                query, _ = self.fixture(text, code)
                result = query()
                self.assertEqual(result["error_code"], "sector_worker_failed")
                self.assertNotIn("PRIVATE_MARKER", str(result))

    def test_source_error_is_sanitized(self):
        query, _ = self.fixture('{"error":"PRIVATE_MARKER"}')
        result = query()
        self.assertEqual(result["error_code"], "sector_source_unavailable")
        self.assertNotIn("PRIVATE_MARKER", str(result))

if __name__ == "__main__":
    unittest.main()