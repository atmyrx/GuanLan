"""Exercise production dispatcher branch without importing main or networking."""
import ast
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]


def load_entry(root):
    tree = ast.parse((BASE / "main.py").read_text(encoding="utf-8-sig"))
    main = next(n for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name == "main")
    branches = [n for n in ast.walk(main)
                if isinstance(n, ast.If)
                and isinstance(n.test, ast.Compare)
                and isinstance(n.test.left, ast.Name)
                and n.test.left.id == "action"
                and any(isinstance(c, ast.Constant)
                        and c.value == "batch_screen"
                        for c in n.test.comparators)]
    if len(branches) != 1:
        raise AssertionError("Expected one production batch dispatcher")
    fn = ast.parse("def entry(params, cmd):\n    out = None\n").body[0]
    fn.body = fn.body + branches[0].body + ast.parse("return out").body
    module = ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[]))
    ns = {"PLUGIN_DIR": str(root), "os": os, "sys": sys,
          "json": json, "time": time,
          "_emit_stdio_output": lambda payload: print(json.dumps(payload, ensure_ascii=False))}
    exec(compile(module, str(BASE / "main.py"), "exec"), ns)
    return ns["entry"]


class BatchEntry(unittest.TestCase):
    def test_oversize_rejected_before_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entry = load_entry(root)
            symbols = ["%06d" % n for n in range(600000, 600031)]
            output = io.StringIO()
            with patch("subprocess.Popen") as spawn:
                with contextlib.redirect_stdout(output):
                    entry({"symbols": symbols}, {})
                spawn.assert_not_called()
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["requested_count"], 31)
            self.assertFalse((root / "market_data").exists())

    def test_old_cache_only_starts_runner_and_closes_logs(self):
        for fail in (False, True):
            with self.subTest(spawn_failure=fail):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    data = root / "market_data"
                    data.mkdir()
                    previous_key = hashlib.md5(
                        b"flow-v2-batch-v6-q5-subsector-v2-fina-disclosed-v1-roe-growth-unknown-v1|600000|True|False"
                    ).hexdigest()[:10]
                    (data / ("batch_result_" + previous_key + ".json")).write_text(
                        json.dumps({"marker": "PREVIOUS"}), encoding="utf-8")
                    streams = []

                    def capture(*args, **kwargs):
                        streams.extend([kwargs["stdout"], kwargs["stderr"]])
                        if fail:
                            raise OSError("synthetic spawn failure")

                    with patch("subprocess.Popen", side_effect=capture) as spawn:
                        result = load_entry(root)({"symbols": ["600000"]}, {})
                    self.assertEqual(spawn.call_count, 1)
                    self.assertEqual(len(streams), 2)
                    self.assertTrue(all(stream.closed for stream in streams))
                    if fail:
                        self.assertEqual(result["status"], "error")
                    else:
                        self.assertEqual(result["result"]["status"], "running")
    def test_old_contract_cache_not_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "market_data"
            data.mkdir()
            old_key = hashlib.md5(
                b"flow-v2-batch-v2|600000|True|False").hexdigest()[:10]
            previous_key = hashlib.md5(
                b"flow-v2-batch-v3-q5-corrective-v1|600000|True|False").hexdigest()[:10]
            (data / ("batch_result_" + previous_key + ".json")).write_text(
                json.dumps({"marker": "PREVIOUS"}), encoding="utf-8")
            previous_version = (
                b"flow-v2-batch-v7-q5-bank-policy-v3-fina-disclosed-v1-roe-growth-unknown-v1"
                b"|600000|True|False")
            (data / ("batch_result_" + hashlib.md5(previous_version).hexdigest()[:10]
                     + ".json")).write_text(json.dumps({"marker": "V7"}), encoding="utf-8")
            missing_inputs = hashlib.sha256(b"\x00\x00").hexdigest()
            new_key = hashlib.md5((
                "flow-v2-batch-v8-q5-bank-inputs-v1-fina-disclosed-v1-roe-growth-unknown-v1|"
                + missing_inputs + "|600000|True|False").encode("utf-8")).hexdigest()[:10]
            (data / ("batch_result_" + old_key + ".json")).write_text(
                json.dumps({"marker": "OLD"}), encoding="utf-8")
            (data / ("batch_result_" + new_key + ".json")).write_text(
                json.dumps({"marker": "NEW"}), encoding="utf-8")
            with patch("subprocess.Popen") as spawn:
                result = load_entry(root)({"symbols": ["600000"]}, {})
                spawn.assert_not_called()
            self.assertEqual(result["result"]["marker"], "NEW")
            self.assertEqual(result["result"]["source"], "cache")


    def test_integer_and_bank_updates_change_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entry = load_entry(root)
            def dispatch(symbol, expect_spawn):
                with patch("subprocess.Popen") as spawn:
                    out = entry({"symbols": symbol}, {})
                self.assertEqual(spawn.call_count, int(expect_spawn))
                if not expect_spawn:
                    return out["result"]["marker"]
                req = json.loads(spawn.call_args.args[0][2])
                self.assertEqual(req["symbols"], ["600000"])
                target = Path(req["out_path"])
                target.write_text(json.dumps({"marker": target.name}), encoding="utf-8")
                return target.name
            start = dispatch(600000, True)
            self.assertEqual(dispatch(["600000"], False), start)
            policy = root / "bank_provision_policy.json"
            policy.write_text('{"600000":140}', encoding="utf-8")
            old_policy = dispatch(600000, True)
            policy.write_text('{"600000":160}', encoding="utf-8")
            new_policy = dispatch(600000, True)
            disclosures = root / "bank_provision_disclosures.json"
            disclosures.write_text("[]", encoding="utf-8")
            new_disclosure = dispatch(600000, True)
            self.assertEqual(len({start, old_policy, new_policy, new_disclosure}), 4)
            self.assertEqual(dispatch(600000, False), new_disclosure)

    def test_active_lock_polls_bounded_and_never_respawns(self):
        from filelock import FileLock
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "market_data"
            data.mkdir()
            missing_inputs = hashlib.sha256(b"\x00\x00").hexdigest()
            key = hashlib.md5((
                "flow-v2-batch-v8-q5-bank-inputs-v1-fina-disclosed-v1-roe-growth-unknown-v1|"
                + missing_inputs + "|600000|True|False").encode("utf-8")).hexdigest()[:10]
            lock = FileLock(str(data / f"batch_{key}.lock"), timeout=0)
            lock.acquire()
            try:
                with patch("subprocess.Popen") as spawn, patch("time.sleep") as sleeper:
                    result = load_entry(root)({"symbols": ["600000"]}, {})
                spawn.assert_not_called()
                self.assertEqual(sleeper.call_count, 5)
                self.assertEqual(result["status"], "success")
                self.assertEqual(result["result"]["status"], "running")
                self.assertTrue(result["result"]["already_running"])
            finally:
                lock.release()

    def test_compact_view_projects_without_mutating_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "market_data"
            data.mkdir()
            entry = load_entry(root)
            sample_cache = {
                "status": "completed",
                "meta": {"total": 2, "pass": 1},
                "summary": [
                    {
                        "symbol": "600001", "verdict": "PASS", "q5_state": "PASS",
                        "screening_contract": "q5-corrective-v1", "warnings": [],
                        "missing_financial_inputs": [], "bank_provision_check": None,
                        "close": 10.5, "pe": 12.0, "rsi6": 52.0,
                    },
                    {
                        "symbol": "600002", "verdict": "REJECT", "reason": "RSI6=75超买",
                        "rejected_by": ["RSI6=75超买"], "screening_contract": "q5-corrective-v1",
                        "q5_state": "PASS", "q5_reasons": ["[PASS] ok"], "q5_coverage_status": "evaluated",
                        "warnings": [], "missing_financial_inputs": [], "bank_provision_check": None,
                        "close": 20.1, "pe": 18.2, "pb": 2.1, "rsi6": 75.0, "flow_2d_sum": -120.5,
                        "flow_dates": ["2026-12-08", "2026-12-09"], "flow_source": "dc",
                    },
                ],
                "details_pass": [
                    {
                        "summary": {"symbol": "600001", "verdict": "PASS"},
                        "full": {"symbol": "600001", "score": 88, "note": "keep"},
                    }
                ],
                "errors": [],
            }
            missing_inputs = hashlib.sha256(b"\x00\x00").hexdigest()
            key = hashlib.md5((
                "flow-v2-batch-v8-q5-bank-inputs-v1-fina-disclosed-v1-roe-growth-unknown-v1|"
                + missing_inputs + "|600001|600002|True|False").encode("utf-8")).hexdigest()[:10]
            cache_path = data / f"batch_result_{key}.json"
            cache_path.write_text(json.dumps(sample_cache, ensure_ascii=False), encoding="utf-8")

            compact_out = entry({"symbols": ["600001", "600002"], "compact": True}, {})["result"]
            self.assertTrue(compact_out["compact"])
            self.assertNotIn("screening_contract", compact_out["summary"][0])
            self.assertNotIn("rejected_by", compact_out["summary"][1])
            self.assertNotIn("flow_dates", compact_out["summary"][1])
            self.assertEqual(compact_out["summary"][1]["reason"], "RSI6=75超买")
            self.assertNotIn("summary", compact_out["details_pass"][0])
            self.assertEqual(compact_out["details_pass"][0]["symbol"], "600001")
            self.assertEqual(compact_out["details_pass"][0]["full"]["score"], 88)

            # Default call still returns full unmutated payload from the exact same cache file
            full_out = entry({"symbols": ["600001", "600002"]}, {})["result"]
            self.assertNotIn("compact", full_out)
            self.assertEqual(full_out["summary"][1]["rejected_by"], ["RSI6=75超买"])
            self.assertIn("summary", full_out["details_pass"][0])
            self.assertEqual(json.loads(cache_path.read_text(encoding="utf-8")), sample_cache)

    def test_audit_queue_unlinked_days_filters_only_unlinked_and_preserves_default(self):
        from datetime import datetime, timedelta, timezone
        from filelock import FileLock
        from decision_audit import audit_queue

        china = timezone(timedelta(hours=8))
        today = datetime.now(china).date()
        recent_day = (today - timedelta(days=2)).isoformat()
        old_day = (today - timedelta(days=30)).isoformat()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "judgments.jsonl").write_text("", encoding="utf-8")
            (root / "results.jsonl").write_text("", encoding="utf-8")
            (root / "reviews.jsonl").write_text("", encoding="utf-8")
            (root / "real_lifecycle.jsonl").write_text("", encoding="utf-8")
            (root / "positions.json").write_text(json.dumps({
                "positions": [{
                    "symbol": "600001", "status": "closed",
                    "position_id": "pos.real.old1", "closed_date": old_day,
                }]
            }), encoding="utf-8")
            (root / "trades.json").write_text(json.dumps([
                {"symbol": "600001", "action": "buy", "date": old_day, "shares": 100},
                {"symbol": "600002", "action": "buy", "date": recent_day, "shares": 200},
            ]), encoding="utf-8")
            (root / "paper_positions.json").write_text(json.dumps({"positions": []}), encoding="utf-8")
            (root / "paper_trades.jsonl").write_text("", encoding="utf-8")

            lock = FileLock(str(root / "audit.lock"))
            full = audit_queue(root, lock, domain="real")
            self.assertEqual(len(full["unlinked_executions"]), 2)
            self.assertNotIn("unlinked_days", full)
            self.assertEqual(len(full["unreviewed_closed_positions"]), 1)

            trimmed = audit_queue(root, lock, domain="real", unlinked_days=7)
            self.assertEqual(len(trimmed["unlinked_executions"]), 1)
            self.assertEqual(trimmed["unlinked_executions"][0]["symbol"], "600002")
            self.assertEqual(trimmed["unlinked_executions_total"], 2)
            self.assertEqual(trimmed["unlinked_executions_omitted"], 1)
            self.assertEqual(trimmed["unlinked_days"], 7)
            # Old unreviewed closed position MUST NOT be dropped by unlinked_days
            self.assertEqual(len(trimmed["unreviewed_closed_positions"]), 1)


if __name__ == "__main__":
    unittest.main()