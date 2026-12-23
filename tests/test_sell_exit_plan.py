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

    def test_autonomous_ratchet_allows_v1_target_extend_and_stop_raise(self):
        v1 = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, hard_stop=9.2, target=10.7, target_action="review"),
            now=lambda: self.confirmed_at, autonomous=True,
            reason_code="initial_plan_sync", basis_summary="Initial sync from daily review",
        )
        self.assertEqual(v1["status"], "confirmed")
        self.assertEqual(v1["previous_version"], 0)
        self.assertEqual(v1["plan"]["version"], 1)
        self.assertEqual(v1["plan"]["revision_mode"], "autonomous_ratchet")
        self.assertEqual(v1["plan"]["reason_code"], "initial_plan_sync")

        v2 = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, expected_version=1, hard_stop=9.2,
                        target=10.9, target_action="review"),
            now=lambda: self.confirmed_at + timedelta(minutes=1), autonomous=True,
            reason_code="target_reached_trend_extend", basis_summary="Volume and flow healthy",
        )
        self.assertEqual(v2["status"], "confirmed")
        self.assertEqual(v2["previous_version"], 1)
        self.assertEqual(v2["plan"]["version"], 2)
        self.assertEqual(v2["changes"], {"target": {"from": 10.7, "to": 10.9}})

        v3 = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, expected_version=2, hard_stop=9.6,
                        target=10.9, target_action="review"),
            now=lambda: self.confirmed_at + timedelta(minutes=2), autonomous=True,
            reason_code="trail_profit_lock",
        )
        self.assertEqual(v3["status"], "confirmed")
        self.assertEqual(v3["previous_version"], 2)
        self.assertEqual(v3["changes"], {"hard_stop": {"from": 9.2, "to": 9.6}})

        path = self.root / "real_exit_plans.jsonl"
        before = path.read_bytes()
        unchanged = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, expected_version=3, hard_stop=9.6,
                        target=10.9, target_action="review"),
            now=lambda: self.confirmed_at + timedelta(minutes=3), autonomous=True,
            reason_code="daily_review_sync",
        )
        self.assertEqual(unchanged["status"], "unchanged")
        self.assertEqual(unchanged["current_version"], 3)
        self.assertEqual(path.read_bytes(), before)

    def test_autonomous_ratchet_rejects_lowering_stop_relaxation_and_bad_reason(self):
        path = self.root / "real_exit_plans.jsonl"
        missing_reason = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, hard_stop=9.2),
            now=lambda: self.confirmed_at, autonomous=True,
        )
        self.assertEqual(missing_reason["reason"], "autonomous_reason_code_required")
        self.assertFalse(path.exists())

        below_ledger = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, hard_stop=8.5),
            now=lambda: self.confirmed_at, autonomous=True,
            reason_code="initial_plan_sync",
        )
        self.assertEqual(below_ledger["reason"], "autonomous_hard_stop_below_ledger_stop")
        self.assertFalse(path.exists())

        v1 = self._confirm(hard_stop=9.5, confirmation="intraday")
        self.assertEqual(v1["status"], "confirmed")
        self.assertEqual(v1["plan"]["revision_mode"], "human_confirmed")
        before = path.read_bytes()

        lowered = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, expected_version=1, hard_stop=9.3, confirmation="intraday"),
            now=lambda: self.confirmed_at + timedelta(minutes=1), autonomous=True,
            reason_code="structure_tighten",
        )
        self.assertEqual(lowered["status"], "rejected")
        self.assertEqual(lowered["reason"], "autonomous_hard_stop_lowering_forbidden")
        self.assertEqual(path.read_bytes(), before)

        relaxed = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(self.params, expected_version=1, hard_stop=9.5, confirmation="close"),
            now=lambda: self.confirmed_at + timedelta(minutes=1), autonomous=True,
            reason_code="daily_review_sync",
        )
        self.assertEqual(relaxed["status"], "rejected")
        self.assertEqual(relaxed["reason"], "autonomous_confirmation_relaxation_forbidden")
        self.assertEqual(path.read_bytes(), before)

        human = self._confirm(expected_version=1, hard_stop=9.3, confirmation="close")
        self.assertEqual(human["status"], "confirmed")
        self.assertEqual(human["plan"]["revision_mode"], "human_confirmed")
        self.assertEqual(human["plan"]["hard_stop"], 9.3)


if __name__ == "__main__":
    unittest.main()