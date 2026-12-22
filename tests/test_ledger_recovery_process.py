"""Process-exit recovery, not a filesystem power-loss test."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]

CHILD = r"""
import os
import sys
sys.path.insert(0, sys.argv[1])
import ledger_recovery as recovery
root, mode = sys.argv[2:4]
store = recovery.RecoveryStore(root, {"cash.json", "positions.json"})
changes = {"cash.json": b'{"cash":900}',
           "positions.json": b'{"shares":10}'}
if mode == "partial":
    store.prepare(changes)
    store.apply_one("cash.json")
    os._exit(71)
elif mode == "committed":
    store.prepare(changes)
    for name in changes:
        store.apply_one(name)
    store.commit()
    os._exit(72)
elif mode == "all_uncommitted":
    store.prepare(changes)
    for name in changes:
        store.apply_one(name)
    os._exit(73)
elif mode == "interrupt_recovery":
    original = recovery.atomic_write_bytes
    def interrupted(path, data):
        original(path, data)
        os._exit(74)
    recovery.atomic_write_bytes = interrupted
    store.recover()
    raise AssertionError("recovery interruption was not reached")
elif mode == "recover":
    store.recover()
else:
    raise AssertionError("unknown fixture mode")
"""


class ProcessRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.before = {"cash.json": b'{"cash":1000}',
                       "positions.json": b'{"shares":0}'}
        self.after = {"cash.json": b'{"cash":900}',
                      "positions.json": b'{"shares":10}'}
        for name, data in self.before.items():
            (self.root / name).write_bytes(data)

    def run_child(self, mode, expected):
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            [sys.executable, "-B", "-c", CHILD, str(BASE),
             str(self.root), mode],
            cwd=self.root, env=env, capture_output=True,
            text=True, timeout=20)
        self.assertEqual(result.returncode, expected,
                         "synthetic child failed: " + result.stderr[-1000:])

    def assert_state(self, expected):
        for name, data in expected.items():
            self.assertEqual((self.root / name).read_bytes(), data)
        self.assertFalse((self.root / ".ledger-recovery.json").exists())

    def test_partial_write_exit_rolls_back_in_new_process(self):
        self.run_child("partial", 71)
        self.run_child("recover", 0)
        self.assert_state(self.before)

    def test_committed_exit_preserves_new_state(self):
        self.run_child("committed", 72)
        self.run_child("recover", 0)
        self.assert_state(self.after)

    def test_recovery_exit_can_be_recovered_again(self):
        self.run_child("all_uncommitted", 73)
        self.run_child("interrupt_recovery", 74)
        self.assertTrue((self.root / ".ledger-recovery.json").exists())
        self.run_child("recover", 0)
        self.run_child("recover", 0)
        self.assert_state(self.before)


if __name__ == "__main__":
    unittest.main()