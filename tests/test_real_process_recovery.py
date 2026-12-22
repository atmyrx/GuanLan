"""Real booking process-exit contracts, synthetic ledgers only."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
NAMES = ("positions.json", "trades.json", "account.json")
CHILD = r"""
import ast, json, os, sys
from pathlib import Path
from datetime import datetime
from functools import wraps
sys.path.insert(0, sys.argv[1])
from filelock import FileLock
from ledger_batch import CommittedOutcomeError
import real_ledger as real
base, root = Path(sys.argv[1]), Path(sys.argv[2])
action, phase = sys.argv[3:5]
ns = {
    "json": json, "os": os, "datetime": datetime, "wraps": wraps,
    "_real_ledger": real, "CommittedOutcomeError": CommittedOutcomeError,
    "DATA_LOCK": FileLock(str(root/"synthetic.lock")),
    "POSITIONS_PATH": str(root/"positions.json"),
    "TRADES_PATH": str(root/"trades.json"),
    "ACCOUNT_PATH": str(root/"account.json"),
    "read_fee_config": lambda: {},
    "_load_risk_config": lambda: {},
    "_risk_gate_check": lambda *a, **k: None,
    "_calc_fees": lambda *a: {"total_fee": 5},
    "_get_name": lambda s: "TEST",
}
names = {
    "synchronized_data", "real_ledger_transaction",
    "read_positions", "save_positions", "read_trades", "save_trades",
    "read_account", "save_account", "position_add", "position_close",
}
tree = ast.parse((base/"main.py").read_text(encoding="utf-8-sig"))
nodes = [n for n in tree.body
         if isinstance(n, ast.FunctionDef) and n.name in names]
assert {n.name for n in nodes} == names
exec(compile(ast.Module(body=nodes, type_ignores=[]),
             str(base/"main.py"), "exec"), ns)
if phase == "partial":
    original = real.RealRecoveryStore.apply_one
    def stop(self, name):
        original(self, name)
        os._exit(81)
    real.RealRecoveryStore.apply_one = stop
elif phase == "committed":
    original = real.RealRecoveryStore.commit
    def stop(self):
        original(self)
        os._exit(82)
    real.RealRecoveryStore.commit = stop
if action == "buy":
    result = ns["position_add"]("600000", "TEST", 10, 100, 9, 12)
elif action in ("sell", "partial_sell"):
    quantity = 100 if action == "partial_sell" else None
    result = ns["position_close"]("600000", 11, shares=quantity)
else:
    result = ns["read_account"]()
assert isinstance(result, dict)
assert result.get("status") not in ("error", "committed_needs_reconciliation")
"""

class RealProcessRecoveryTests(unittest.TestCase):
    def child(self, root, action, phase, expected):
        env = dict(os.environ)
        env["TUSHARE_TOKEN"] = ""
        result = subprocess.run(
            [sys.executable, "-B", "-c", CHILD, str(BASE),
             str(root), action, phase],
            cwd=root, env=env, capture_output=True,
            text=True, encoding="utf-8", timeout=25)
        self.assertEqual(result.returncode, expected, result.stderr[-1500:])

    def snapshot(self, root):
        return {name: (root/name).read_bytes() if (root/name).exists() else None
                for name in (*NAMES, "real_lifecycle.jsonl")}

    def test_real_entries_recover_in_new_process(self):
        for action in ("buy", "sell", "partial_sell"):
            for phase, code in (("partial", 81), ("committed", 82)):
                with self.subTest(action=action, phase=phase):
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        positions = [] if action == "buy" else [{
                            "symbol": "600000", "name": "TEST",
                            "status": "active", "shares": 200, "cost": 10,
                            "entry_date": "2020-01-01"}]
                        (root/NAMES[0]).write_text(
                            json.dumps({"positions": positions}), encoding="utf-8")
                        (root/NAMES[1]).write_text("[]", encoding="utf-8")
                        (root/NAMES[2]).write_text(json.dumps({
                            "total_capital": 10000, "available_cash": 10000}),
                            encoding="utf-8")
                        before = self.snapshot(root)
                        journal = root/".real-ledger-recovery.json"
                        self.child(root, action, phase, code)
                        self.assertTrue(journal.exists())
                        self.child(root, "query", "normal", 0)
                        self.assertFalse(journal.exists())
                        if phase == "partial":
                            self.assertEqual(self.snapshot(root), before)
                        else:
                            cash = json.loads((root/NAMES[2]).read_bytes())
                            self.assertEqual(cash["available_cash"], {
                                "buy": 8995, "sell": 12195,
                                "partial_sell": 11095}[action])
                            trades = json.loads((root/NAMES[1]).read_bytes())
                            events = [json.loads(line) for line in (
                                root / "real_lifecycle.jsonl").read_text(encoding="utf-8").splitlines()]
                            self.assertEqual(len(trades), 1)
                            self.assertEqual(len(events), 1)
                            self.assertEqual(trades[0]["position_id"], events[0]["position_id"])
                            self.assertEqual(trades[0]["event_id"], events[0]["event_id"])
                            self.assertEqual(events[0]["event_type"], {
                                "buy": "POSITION_OPENED", "sell": "POSITION_CLOSED",
                                "partial_sell": "POSITION_REDUCED"}[action])
                            self.assertEqual(trades[0]["action"],
                                             "buy" if action == "buy" else "sell")
                            ps = json.loads(
                                (root/NAMES[0]).read_bytes())["positions"]
                            if action == "sell":
                                self.assertEqual(ps[0]["status"], "closed")
                            else:
                                self.assertEqual(ps[0]["shares"], 100)
                            if action == "partial_sell":
                                self.assertEqual(ps[0]["cost"], 10)
                        stable = self.snapshot(root)
                        self.child(root, "query", "normal", 0)
                        self.assertEqual(self.snapshot(root), stable)

if __name__ == "__main__":
    unittest.main()