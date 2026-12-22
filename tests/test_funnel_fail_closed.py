"""Funnel failures must stop downstream work; no production execution."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class FunnelFailClosedTests(unittest.TestCase):
    def test_later_stages_reject_business_failure_even_with_zero_exit(self):
        ns = dict(sys=sys, os=os, json=json, subprocess=subprocess,
                  BASE=BASE, STEP_TIMEOUT=1)
        functions_from(BASE / "funnel_daily.py", ["run_step"], ns)
        for name in ("market_filter.py", "tech_check.py"):
            for payload in ({"status": "fail"}, {"error": "synthetic"},
                            [], {"status": "unknown"}):
                with self.subTest(name=name, payload=payload):
                    result = SimpleNamespace(
                        returncode=0, stdout=json.dumps(payload), stderr="")
                    with patch("subprocess.run", return_value=result):
                        actual = ns["run_step"](name, "20261016")
                    self.assertIs(actual["ok"], False, actual)

    def test_first_failure_stops_remaining_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Mock(return_value={
                "step": "market_snapshot.py", "ok": False,
                "error": "synthetic failure"})
            ns = dict(sys=sys, json=json, date=date, datetime=datetime,
                      DATA_DIR=Path(tmp), run_step=run)
            functions_from(BASE / "funnel_daily.py", ["main"], ns)
            with patch.object(sys, "argv", ["funnel_daily.py", "20261016"]):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    with self.assertRaises(SystemExit) as caught:
                        ns["main"]()
            self.assertEqual(caught.exception.code, 1)
            self.assertEqual(run.call_count, 1,
                             "failed prerequisite must block downstream stages")
            self.assertEqual(json.loads(output.getvalue())["status"], "fail")
            self.assertEqual(list(Path(tmp).iterdir()), [])

if __name__ == "__main__":
    unittest.main()