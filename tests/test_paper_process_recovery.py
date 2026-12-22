"""Actual paper handle process-exit recovery; synthetic files only."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
NAMES = ("paper_positions.json", "paper_trades.jsonl",
         "paper_account.json", "judgments.jsonl")

CHILD = r"""
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import paper_trading as paper
from datetime import datetime, timedelta, timezone
class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        instant = datetime(2026, 10, 19, 10, 0,
                           tzinfo=timezone(timedelta(hours=8)))
        return instant.astimezone(tz) if tz is not None else instant.replace(tzinfo=None)
paper.datetime = FixedDatetime
from ledger_recovery import RecoveryStore
from filelock import FileLock
root = Path(sys.argv[2])
action, phase = sys.argv[3:5]
for key, name in (
    ("P_POSITIONS", "paper_positions.json"),
    ("P_TRADES", "paper_trades.jsonl"),
    ("P_ACCOUNT", "paper_account.json"),
    ("P_JUDGMENTS", "judgments.jsonl"),
    ("P_SNAPDIR", "snapshots")):
    setattr(paper, key, str(root / name))
host = {
    "DATA_LOCK": FileLock(str(root / "guanlan.lock")),
    "_load_risk_config": lambda: {},
    "_risk_gate_check": lambda *a, **k: None,
    "_calc_fees": lambda *a: {"total_fee": 5},
    "_get_name": lambda s: "TEST",
    "read_positions": lambda: [],
    "_tushare_api": lambda *a, **k: {
        "fields": ["cal_date", "is_open"], "items": [["20261019", 1]]},
    "get_realtime_quote": lambda s: {
        "名称": "TEST", "最新价": 10, "今开": 10,
        "最高": 10.2, "最低": 9.8, "昨收": 10,
        "成交量": 100000, "时间戳": "2026-10-19 10:00:00"},
}
if phase == "partial":
    original = RecoveryStore.apply_one
    def interrupted(self, name):
        original(self, name)
        os._exit(81)
    RecoveryStore.apply_one = interrupted
elif phase == "committed":
    original = RecoveryStore.commit
    def interrupted(self):
        original(self)
        os._exit(82)
    RecoveryStore.commit = interrupted
if action == "buy":
    command = "paper_buy"
    params = dict(group="exp", intent="intuition_test",
                  expectation="synthetic", shares=100,
                  stop_loss=9, target=12, conviction=.6)
elif action in ("sell", "partial_sell"):
    command = "paper_sell"
    params = {"intent": "discipline"}
    if action == "partial_sell":
        params["shares"] = 100
else:
    command, params = "paper_portfolio", {}
result = paper.handle(command, params, "600000", {}, host=host)
if result.get("status") in ("error", "committed_needs_reconciliation"):
    raise AssertionError(result)
if command in ("paper_buy", "paper_sell"):
    expected_status = "added" if command == "paper_buy" else "closed"
    if result.get("status") != expected_status:
        raise AssertionError(result)
print("PAPER_ENTRY_OK")
"""

class PaperProcessRecovery(unittest.TestCase):
    def run_child(self, root, action, phase, code):
        env = dict(os.environ)
        env["TUSHARE_TOKEN"] = ""
        p = subprocess.run(
            [sys.executable, "-B", "-c", CHILD, str(BASE),
             str(root), action, phase],
            cwd=root, env=env, capture_output=True,
            text=True, encoding="utf-8", timeout=25)
        self.assertEqual(p.returncode, code, p.stderr[-1500:])

    def snapshot(self, root):
        return {name: (root/name).read_bytes()
                if (root/name).exists() else None for name in NAMES}

    def test_actual_entries_recover_after_process_exit(self):
        for action in ("buy", "sell", "partial_sell"):
            for phase, code in (("partial", 81), ("committed", 82)):
                with self.subTest(action=action, phase=phase):
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        (root/NAMES[2]).write_text(json.dumps({
                            "paper_capital": 10000,
                            "available_cash": 10000}), encoding="utf-8")
                        positions = [] if action == "buy" else [{
                            "symbol": "600000", "name": "TEST",
                            "status": "active", "shares": 200, "cost": 10,
                            "group": "exp", "stop_loss": 9, "target": 12,
                            "entry_date": "2020-01-01"}]
                        (root/NAMES[0]).write_text(
                            json.dumps({"positions": positions}),
                            encoding="utf-8")
                        before = self.snapshot(root)
                        self.run_child(root, action, phase, code)
                        self.assertTrue(
                            (root/".ledger-recovery.json").exists())
                        self.run_child(root, "query", "normal", 0)
                        self.assertFalse(
                            (root/".ledger-recovery.json").exists())
                        if phase == "partial":
                            self.assertEqual(self.snapshot(root), before)
                        else:
                            cash = json.loads((root/NAMES[2]).read_bytes())
                            expected = {"buy": 8995, "sell": 11995,
                                        "partial_sell": 10995}[action]
                            self.assertEqual(cash["available_cash"], expected)
                            rows = [json.loads(line) for line in
                                    (root/NAMES[1]).read_bytes().splitlines()]
                            self.assertEqual(len(rows), 1)
                            ps = json.loads(
                                (root/NAMES[0]).read_bytes())["positions"]
                            if action == "sell":
                                self.assertEqual(ps[0]["status"], "closed")
                            else:
                                self.assertEqual(ps[0]["shares"], 100)
                            if action == "buy":
                                js = (root/NAMES[3]).read_bytes().splitlines()
                                self.assertEqual(len(js), 1)
                        stable = self.snapshot(root)
                        self.run_child(root, "query", "normal", 0)
                        self.assertEqual(self.snapshot(root), stable)

if __name__ == "__main__":
    unittest.main()