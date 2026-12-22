"""Actual confirmed-fill importer process tests; temporary ledgers only."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
NAMES = ("account.json", "positions.json", "trades.json")
CHILD = r"""
import json, os, sys, time
from pathlib import Path
from datetime import datetime, timezone, timedelta
sys.path.insert(0, sys.argv[1])
from filelock import FileLock
import real_ledger as ledger
from confirmed_fill import import_confirmed_fill
root = Path(sys.argv[2])
mode, rid, eid, worker = sys.argv[3:7]
paths = {key: root / (key + ".json")
         for key in ("account", "positions", "trades")}
lock = FileLock(str(root / "fixture.lock"))
if mode == "recover":
    with ledger.access(list(paths.values()), lock):
        pass
    sys.exit(0)
if mode == "pair":
    (root / ("ready_" + worker)).write_text("ready")
    deadline = time.monotonic() + 15
    while not (root / "start").exists():
        if time.monotonic() > deadline:
            raise RuntimeError("barrier timeout")
        time.sleep(.01)
if mode == "partial":
    original = ledger.RealRecoveryStore.apply_one
    def interrupted(self, name):
        original(self, name)
        os._exit(81)
    ledger.RealRecoveryStore.apply_one = interrupted
if mode == "committed":
    original = ledger.RealRecoveryStore.commit
    def interrupted(self):
        original(self)
        os._exit(82)
    ledger.RealRecoveryStore.commit = interrupted
fill = {
    "request_id": rid, "account_alias": "test-account",
    "execution_id": eid, "symbol": "600000", "side": "buy",
    "executed_at": "2026-11-02T09:35:00+08:00",
    "price": "10", "shares": 100, "fee_mode": "actual",
    "total_fee": "5", "evidence_type": "manual_confirmation",
    "evidence_ref": "synthetic"}
result = import_confirmed_fill(
    fill, paths=paths, lock=lock, account_alias="test-account",
    now=datetime(2026, 11, 2, 10, tzinfo=timezone(timedelta(hours=8))))
assert result["booking_status"] in ("booked", "duplicate"), result
print(json.dumps(result))
"""


class ConfirmedFillProcess(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, value in zip(NAMES, (
                {"total_capital": 10000, "available_cash": 10000},
                {"positions": []}, [])):
            (self.root / name).write_text(json.dumps(value), encoding="utf-8")

    def command(self, mode, rid="fixture.1", eid="execution.1", worker="0"):
        return [sys.executable, "-B", "-c", CHILD, str(BASE),
                str(self.root), mode, rid, eid, worker]

    def run_child(self, mode, expected=0):
        result = subprocess.run(
            self.command(mode), cwd=self.root, capture_output=True,
            text=True, encoding="utf-8", timeout=25,
            env={**os.environ, "TUSHARE_TOKEN": ""})
        self.assertEqual(result.returncode, expected, result.stderr[-1500:])

    def snapshot(self):
        return {name: (self.root / name).read_bytes() for name in NAMES}

    def assert_bookings(self, count):
        account = json.loads((self.root / NAMES[0]).read_bytes())
        positions = json.loads((self.root / NAMES[1]).read_bytes())["positions"]
        trades = json.loads((self.root / NAMES[2]).read_bytes())
        self.assertEqual(account["available_cash"], 10000 - count * 1005)
        self.assertEqual(len(account["_confirmed_fills_v1"]), count)
        self.assertEqual(len(trades), count)
        self.assertEqual(positions[0]["shares"], count * 100)
        self.assertEqual(positions[0]["cost"], 10.05)
        self.assertFalse((self.root / ".real-ledger-recovery.json").exists())

    def pair(self, same_execution):
        processes = []
        try:
            for i in range(2):
                eid = "execution.1" if same_execution else "execution." + str(i)
                processes.append(subprocess.Popen(
                    self.command("pair", "fixture." + str(i), eid, str(i)),
                    cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8",
                    env={**os.environ, "TUSHARE_TOKEN": ""}))
            deadline = time.monotonic() + 20
            while len(list(self.root.glob("ready_*"))) != 2:
                if time.monotonic() > deadline or any(
                        p.poll() is not None for p in processes):
                    self.fail("child failed before barrier")
                time.sleep(.02)
            (self.root / "start").write_text("go")
            statuses = []
            for p in processes:
                stdout, stderr = p.communicate(timeout=25)
                self.assertEqual(p.returncode, 0, stderr[-1500:])
                statuses.append(json.loads(stdout)["booking_status"])
            self.assert_bookings(1 if same_execution else 2)
            self.assertCountEqual(
                statuses, ["booked", "duplicate"] if same_execution
                else ["booked", "booked"])
        finally:
            for p in processes:
                if p.poll() is None:
                    p.kill()
                p.communicate()

    def test_same_execution_different_requests_concurrently_books_once(self):
        self.pair(True)

    def test_distinct_concurrent_fills_preserve_both_cash_updates(self):
        self.pair(False)

    def test_partial_process_exit_recovers_then_retry_books_once(self):
        before = self.snapshot()
        self.run_child("partial", 81)
        self.assertTrue((self.root / ".real-ledger-recovery.json").exists())
        self.run_child("recover")
        self.assertEqual(self.snapshot(), before)
        self.run_child("normal")
        self.assert_bookings(1)

    def test_committed_response_loss_replay_does_not_book_twice(self):
        self.run_child("committed", 82)
        committed = self.snapshot()
        self.run_child("normal")
        self.assertEqual(self.snapshot(), committed)
        self.run_child("normal")
        self.assertEqual(self.snapshot(), committed)
        self.assert_bookings(1)


if __name__ == "__main__":
    unittest.main()