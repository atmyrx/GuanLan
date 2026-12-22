"""Full-entry process interruption: real handle() business paths.
Synthetic quotes, temporary ledgers; production data untouched."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]

CHILD = r"""
import importlib.util, json, os, sys
from pathlib import Path

BASE, root_s, mode = sys.argv[1], sys.argv[2], sys.argv[3]
root = Path(root_s)
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "tests"))

import ledger_recovery as recovery

# Reuse the offline fixture: temporary ledgers + synthetic host.
import test_pr_regressions as fx
case = fx.PaperRegression(methodName="test_zero_conviction_is_recorded")
case.setUp()
paper, host, params = case.paper, case.host, case.params
from filelock import FileLock
for key, name in (
    ("P_POSITIONS", "positions.json"), ("P_TRADES", "trades.jsonl"),
    ("P_ACCOUNT", "account.json"), ("P_JUDGMENTS", "judgments.jsonl"),
    ("P_SNAPDIR", "snapshots")):
    setattr(paper, key, str(root / name))
host["DATA_LOCK"] = FileLock(str(root / "guanlan.lock"))
host["read_positions"] = lambda: []

def do_buy():
    r = paper.handle("paper_buy", params, "600000", {}, host=host)
    if r.get("status") != "added":
        print(json.dumps(r, ensure_ascii=False), file=sys.stderr)
        os._exit(99)

def do_sell_expect_interrupt():
    paper._t1_sellable = lambda *a, **k: (True, False)
    r = paper.handle("paper_sell", {"intent": "discipline"},
                     "600000", {}, host=host)
    print("sell returned without interruption: "
          + json.dumps(r, ensure_ascii=False), file=sys.stderr)
    os._exit(97)

def arm_first_ledger_write_exit(code):
    orig = recovery.atomic_write_bytes
    state = {"n": 0}
    def counting(path, data):
        orig(path, data)
        state["n"] += 1
        if state["n"] >= 1:
            os._exit(code)
    recovery.atomic_write_bytes = counting

def arm_committed_journal_exit(code):
    orig = recovery.atomic_write_json
    def watching(path, record):
        orig(path, record)
        if (isinstance(record, dict)
                and record.get("state") == "committed"):
            os._exit(code)
    recovery.atomic_write_json = watching

if mode == "buy":
    do_buy()
elif mode == "portfolio":
    r = paper.handle("paper_portfolio", {}, "", {}, host=host)
    if r.get("status") == "error":
        print(json.dumps(r, ensure_ascii=False), file=sys.stderr)
        os._exit(98)
elif mode == "buy_partial":
    arm_first_ledger_write_exit(81)
    do_buy()
    os._exit(96)
elif mode == "buy_committed":
    arm_committed_journal_exit(82)
    do_buy()
    os._exit(96)
elif mode == "sell_partial":
    do_buy()
    arm_first_ledger_write_exit(83)
    do_sell_expect_interrupt()
elif mode == "sell_committed":
    do_buy()
    arm_committed_journal_exit(84)
    do_sell_expect_interrupt()
else:
    raise AssertionError("unknown e2e fixture mode")
"""


class PaperE2EProcessRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "account.json").write_text(json.dumps({
            "paper_capital": 100000, "available_cash": 100000}),
            encoding="utf-8")

    def run_child(self, mode, expected):
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            [sys.executable, "-B", "-c", CHILD, str(BASE),
             str(self.root), mode],
            cwd=self.root, env=env, capture_output=True,
            text=True, timeout=60)
        self.assertEqual(
            result.returncode, expected,
            "child mode=%s rc=%s stderr=%s" % (
                mode, result.returncode, result.stderr[-800:]))
        return result

    def ledger_state(self):
        positions = json.loads(
            (self.root / "positions.json").read_text(encoding="utf-8")
        )["positions"] if (self.root / "positions.json").exists() else []
        trades = [json.loads(line) for line in
                  (self.root / "trades.jsonl").read_text(
                      encoding="utf-8").splitlines()
                  ] if (self.root / "trades.jsonl").exists() else []
        account = json.loads(
            (self.root / "account.json").read_text(encoding="utf-8"))
        return positions, trades, account

    def assert_ledgers(self, n_positions, cash, n_trades, last_action=None):
        positions, trades, account = self.ledger_state()
        self.assertEqual(len(positions), n_positions, positions)
        self.assertEqual(account["available_cash"], cash, account)
        self.assertEqual(len(trades), n_trades, trades)
        if last_action is not None:
            self.assertEqual(trades[-1]["action"], last_action, trades)
        self.assertFalse(
            (self.root / ".ledger-recovery.json").exists(),
            "recovery journal must be cleaned after reconciliation")

    def test_buy_partial_apply_exit_rolls_back_in_new_process(self):
        self.run_child("buy_partial", 81)
        self.run_child("buy", 0)
        self.assert_ledgers(1, 98995, 1, last_action="buy")

    def test_buy_committed_exit_preserves_purchase(self):
        self.run_child("buy_committed", 82)
        self.run_child("portfolio", 0)
        self.assert_ledgers(1, 98995, 1, last_action="buy")

    def test_sell_partial_apply_exit_keeps_position(self):
        self.run_child("sell_partial", 83)
        self.run_child("portfolio", 0)
        self.assert_ledgers(1, 98995, 1, last_action="buy")

    def test_sell_committed_exit_settles_sale(self):
        self.run_child("sell_committed", 84)
        self.run_child("portfolio", 0)
        self.assert_ledgers(1, 99990, 2, last_action="sell")
        positions, _, _ = self.ledger_state()
        self.assertEqual(positions[0]["status"], "closed")
        self.assertEqual(
            len([p for p in positions if p.get("status") == "active"]), 0)


if __name__ == "__main__":
    unittest.main()