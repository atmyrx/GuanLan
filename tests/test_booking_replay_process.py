"""Committed response-loss replay across processes; synthetic ledgers only."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from test_real_process_recovery import CHILD as REAL_CHILD
from test_paper_process_recovery import CHILD as PAPER_CHILD

BASE = Path(__file__).resolve().parents[1]

def replace_once(source, old, new):
    if source.count(old) != 1:
        raise AssertionError("process fixture anchor changed")
    return source.replace(old, new, 1)

def real_script():
    source = replace_once(
        REAL_CHILD,
        'ns["position_add"]("600000", "TEST", 10, 100, 9, 12)',
        'ns["position_add"]("600000", "TEST", 10, 100, 9, 12, '
        'request_id="fixture:response-loss:1")')
    return replace_once(
        source,
        'ns["position_close"]("600000", 11, shares=quantity)',
        'ns["position_close"]("600000", 11, shares=quantity, '
        'request_id="fixture:response-loss:1")')

def paper_script():
    return replace_once(
        PAPER_CHILD,
        'result = paper.handle(command, params, "600000", {}, host=host)',
        'params["request_id"] = "fixture:response-loss:1"\n'
        'result = paper.handle(command, params, "600000", {}, host=host)')

class BookingReplayProcessTests(unittest.TestCase):
    def child(self, source, root, action, phase, expected):
        env = dict(os.environ)
        env["TUSHARE_TOKEN"] = ""
        result = subprocess.run(
            [sys.executable, "-B", "-c", source, str(BASE),
             str(root), action, phase],
            cwd=root, env=env, capture_output=True, text=True,
            encoding="utf-8", timeout=25)
        self.assertEqual(result.returncode, expected, result.stderr[-1500:])

    def test_committed_response_loss_replays_without_second_booking(self):
        for kind in ("real", "paper"):
            for action in ("buy", "sell", "partial_sell"):
                with self.subTest(kind=kind, action=action):
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        paper = kind == "paper"
                        prefix = "paper_" if paper else ""
                        pos_path = root / (prefix + "positions.json")
                        account_path = root / (prefix + "account.json")
                        trade_path = root / (
                            "paper_trades.jsonl" if paper else "trades.json")
                        positions = [] if action == "buy" else [{
                            "symbol": "600000", "name": "TEST",
                            "status": "active", "shares": 300, "cost": 10,
                            "entry_date": "2020-01-01", "group": "exp",
                            "stop_loss": 9, "target": 12}]
                        pos_path.write_text(json.dumps(
                            {"positions": positions}), encoding="utf-8")
                        account_path.write_text(json.dumps({
                            "paper_capital" if paper else "total_capital": 10000,
                            "available_cash": 10000}), encoding="utf-8")
                        trade_path.write_bytes(b"" if paper else b"[]")
                        source = paper_script() if paper else real_script()
                        self.child(source, root, action, "committed", 82)
                        files = [pos_path, account_path, trade_path]
                        if paper:
                            files.append(root / "judgments.jsonl")
                        def snapshot():
                            return {p.name: p.read_bytes() if p.exists() else None
                                    for p in files}
                        committed = snapshot()
                        for _ in range(2):
                            self.child(source, root, action, "normal", 0)
                            self.assertEqual(snapshot(), committed)
                        account = json.loads(account_path.read_bytes())
                        self.assertEqual(len(account["_booking_receipts_v1"]), 1)
                        rows = (
                            [json.loads(line) for line in trade_path.read_bytes().splitlines()]
                            if paper else json.loads(trade_path.read_bytes()))
                        self.assertEqual(len(rows), 1)
                        ps = json.loads(pos_path.read_bytes())["positions"]
                        if action == "partial_sell":
                            self.assertEqual(ps[0]["shares"], 200)
                        journal = root / (
                            ".ledger-recovery.json" if paper
                            else ".real-ledger-recovery.json")
                        self.assertFalse(journal.exists())

if __name__ == "__main__":
    unittest.main()