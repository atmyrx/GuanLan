"""Increase-specific process tests. All ledger paths point to temp fixtures."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from test_acceptance_concurrency import CHILD as CONCURRENT
from test_real_process_recovery import CHILD as RECOVERY

BASE = Path(__file__).resolve().parents[1]
NAMES = ("positions.json", "trades.json", "account.json")

def replace_once(source, old, new):
    if source.count(old) != 1:
        raise AssertionError("fixture anchor changed")
    return source.replace(old, new, 1)

def concurrent_script():
    source = replace_once(CONCURRENT,
                          '"command":"position_add"',
                          '"command":"position_increase"')
    return replace_once(source,
                        'result["result"].get("status")=="added"',
                        'result["result"].get("status")=="increased"')

def recovery_script():
    source = replace_once(RECOVERY,
        '"read_account", "save_account", "position_add", "position_close",',
        '"read_account", "save_account", "position_add", "position_close", "position_increase",')
    source = replace_once(source,
        '"_load_risk_config": lambda: {},',
        '"_load_risk_config": lambda: {}, "_load_risk_state": lambda: {},')
    return replace_once(source,
        'ns["position_add"]("600000", "TEST", 10, 100, 9, 12)',
        'ns["position_increase"]("600000", 10, 100, request_id="fixture:increase:crash")')

class IncreaseProcessTests(unittest.TestCase):
    def seed(self, root, symbol):
        documents = (
            {"positions": [{"symbol": symbol, "name": "SYNTHETIC",
                            "status": "active", "shares": 100, "cost": 10,
                            "stop_loss": 9, "target": 12,
                            "entry_date": "2020-01-01", "hwm": 13}]},
            [],
            {"total_capital": 100000, "available_cash": 100000})
        for name, data in zip(NAMES, documents):
            (root / name).write_text(json.dumps(data), encoding="utf-8")

    def snapshot(self, root):
        return {name: (root / name).read_bytes() for name in NAMES}

    def child(self, root, action, phase, expected):
        result = subprocess.run(
            [sys.executable, "-B", "-c", recovery_script(), str(BASE),
             str(root), action, phase], cwd=root,
            env={**os.environ, "TUSHARE_TOKEN": ""},
            capture_output=True, text=True, encoding="utf-8", timeout=25)
        self.assertEqual(result.returncode, expected, result.stderr[-1500:])

    def test_partial_crash_rolls_back_then_retry_books_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.seed(root, "600000")
            before = self.snapshot(root)
            self.child(root, "buy", "partial", 81)
            self.assertTrue((root / ".real-ledger-recovery.json").exists())
            self.child(root, "query", "normal", 0)
            self.assertEqual(self.snapshot(root), before)
            self.child(root, "buy", "normal", 0)
            self.assert_crash_booking(root)
            stable = self.snapshot(root)
            self.child(root, "buy", "normal", 0)
            self.assertEqual(self.snapshot(root), stable)

    def assert_crash_booking(self, root):
        account = json.loads((root / NAMES[2]).read_bytes())
        self.assertEqual(account["available_cash"], 98995)
        self.assertEqual(len(account["_booking_receipts_v1"]), 1)
        trades = json.loads((root / NAMES[1]).read_bytes())
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["shares"], 100)
        pos = json.loads((root / NAMES[0]).read_bytes())["positions"][0]
        self.assertEqual(pos["shares"], 200)
        self.assertEqual(pos["cost"], 10.025)
        self.assertEqual(pos["entry_date"], "2020-01-01")
        self.assertEqual(pos["hwm"], 13)
        self.assertFalse((root / ".real-ledger-recovery.json").exists())

    def test_committed_response_loss_replay_does_not_add_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.seed(root, "600000")
            self.child(root, "buy", "committed", 82)
            self.child(root, "buy", "normal", 0)
            self.assert_crash_booking(root)
            stable = self.snapshot(root)
            self.child(root, "buy", "normal", 0)
            self.assertEqual(self.snapshot(root), stable)

    def run_pair(self, same):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.seed(root, "000001")
            processes = []
            try:
                for i in range(2):
                    rid = "fixture:shared" if same else "fixture:increase:" + str(i)
                    processes.append(subprocess.Popen(
                        [sys.executable, "-B", "-c", concurrent_script(),
                         str(BASE), str(root), "000001", rid, str(i)],
                        cwd=root, env={**os.environ, "TUSHARE_TOKEN": ""},
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding="utf-8"))
                deadline = time.monotonic() + 20
                while len(list(root.glob("ready_*"))) < 2:
                    if time.monotonic() > deadline or any(
                            p.poll() is not None for p in processes):
                        self.fail("children failed before barrier")
                    time.sleep(.02)
                (root / "start").write_text("go", encoding="utf-8")
                outputs = []
                for process in processes:
                    stdout, stderr = process.communicate(timeout=25)
                    self.assertEqual(process.returncode, 0, stderr[-1500:])
                    outputs.append(json.loads(stdout)["result"])
                count = 1 if same else 2
                account = json.loads((root / NAMES[2]).read_bytes())
                trades = json.loads((root / NAMES[1]).read_bytes())
                pos = json.loads((root / NAMES[0]).read_bytes())["positions"][0]
                self.assertEqual(account["available_cash"], 100000 - count * 1005)
                self.assertEqual(len(trades), count)
                self.assertEqual(len(account["_booking_receipts_v1"]), count)
                self.assertEqual(pos["shares"], 100 + count * 100)
                self.assertAlmostEqual(pos["cost"] * pos["shares"],
                                       1000 + count * 1005, delta=.02)
                self.assertEqual(pos["entry_date"], "2020-01-01")
                if same:
                    self.assertEqual(outputs[0], outputs[1])
                self.assertFalse((root / ".real-ledger-recovery.json").exists())
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()

    def test_same_request_concurrent_increase_books_once(self):
        self.run_pair(True)

    def test_distinct_concurrent_increases_preserve_both_updates(self):
        self.run_pair(False)

if __name__ == "__main__":
    unittest.main()