import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from filelock import FileLock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sell_checker import read_sell_snapshot
from sell_exit_plan import confirm_exit_plan


class SellExitPlan(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.lock = FileLock(str(self.root / "fixture.lock"))
        self.symbol = "600000"
        self.position_id = "pos.real.first"
        self.confirmed_at = datetime.fromisoformat("2026-12-03T10:05:00+08:00")
        self._write_position(self.position_id)
        (self.root / "trades.json").write_bytes(b"[]")
        (self.root / "account.json").write_bytes(b'{"available_cash":1000}')
        self.params = {
            "position_id": self.position_id,
            "expected_version": 0,
            "thesis": "Fixture thesis",
            "invalidation": "Fixture invalidation",
            "hard_stop": 9.5,
            "confirmation": "close",
        }

    def _write_position(self, identity):
        with self.lock:
            row = {"symbol": self.symbol, "status": "active", "shares": 100,
                   "position_id": identity, "stop_loss": 9.0}
            (self.root / "positions.json").write_text(
                json.dumps({"positions": [row]}), encoding="utf-8"
            )

    def _confirm(self, **updates):
        return confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, **updates), now=lambda: self.confirmed_at,
        )

    def _read(self, as_of):
        return read_sell_snapshot(
            self.root, self.lock, domain="real", symbol=self.symbol, as_of=as_of,
        )

    def test_confirmation_only_writes_plan_and_does_not_backdate(self):
        names = ("positions.json", "trades.json", "account.json")
        before = {name: (self.root / name).read_bytes() for name in names}
        result = self._confirm()
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(result["plan"]["effective_at"], self.confirmed_at.isoformat())
        self.assertEqual(result["plan"]["version"], 1)
        self.assertEqual(
            self._read(self.confirmed_at - timedelta(seconds=1))["exit_plan"]["status"],
            "unconfirmed",
        )
        current = self._read(self.confirmed_at)
        self.assertEqual(current["exit_plan"]["plan"]["hard_stop"], 9.5)
        self.assertEqual(current["position"]["stop_loss"], 9.0)
        for name, expected in before.items():
            self.assertEqual((self.root / name).read_bytes(), expected, name)

    def test_stale_expected_version_does_not_replace_record(self):
        self.assertEqual(self._confirm()["status"], "confirmed")
        path = self.root / "real_exit_plans.jsonl"
        before = path.read_bytes()
        second = self._confirm(hard_stop=9.8)
        self.assertEqual(second["status"], "conflict")
        self.assertEqual(second["current_version"], 1)
        self.assertEqual(path.read_bytes(), before)

    def test_reopened_symbol_does_not_inherit_or_accept_old_plan(self):
        self.assertEqual(self._confirm()["status"], "confirmed")
        self._write_position("pos.real.reopened")
        current = self._read(self.confirmed_at)
        self.assertEqual(current["position"]["position_id"], "pos.real.reopened")
        self.assertEqual(current["exit_plan"]["status"], "unconfirmed")
        self.assertEqual(
            self._confirm(expected_version=1)["reason"],
            "position_identity_changed_or_unknown",
        )


if __name__ == "__main__":
    unittest.main()