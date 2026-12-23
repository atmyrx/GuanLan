"""Persistent follow-up tests; synthetic books in temporary directories only."""
import json
import multiprocessing
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from filelock import FileLock

from booking_followup_store import (
    advance, confirm_review_proposal, discover, list_review_work,
    read_for_review, submit_review,
)
from real_ledger import RealRecoveryStore
from sell_checker import _PLAN_FILES


_NOW = 1796350000


def _claim_in_process(root, intent):
    lock = FileLock(str(Path(root) / "fixture.lock"))
    result = advance(root, lock, intent, now=_NOW, lease_seconds=60)
    return result["status"], bool(result.get("state", {}).get("lease_token")), result.get("reason")


class BookingFollowupStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock = FileLock(str(self.root / "fixture.lock"))
        self.intent = {
            "domain": "real", "event_id": "evt.real.buy",
            "position_id": "pos.real.first", "work_kind": "initial_exit_plan_review",
        }
        self.position = {
            "symbol": "600000", "status": "active", "shares": 100,
            "cost": 10.05, "position_id": self.intent["position_id"],
        }
        self.trade = {
            "symbol": "600000", "action": "buy", "shares": 100, "price": 10,
            "date": "2026-12-04", "position_id": self.intent["position_id"],
            "event_id": self.intent["event_id"],
        }
        self.write("positions.json", {"positions": [self.position]})
        self.write("trades.json", [self.trade])
        self.write("account.json", {"available_cash": 1000})
        self.write_event(self.intent)

    def write(self, name, value, *, lines=False):
        text = json.dumps(value) + ("\n" if lines else "")
        (self.root / name).write_text(text, encoding="utf-8")

    def write_event(self, intent):
        self.write("real_lifecycle.jsonl", {
            "event_id": intent["event_id"], "position_id": intent["position_id"],
            "domain": "real", "symbol": "600000",
            "followup_intents": [intent["work_kind"]],
        }, lines=True)

    def claim(self, intent=None, *, now=_NOW):
        return advance(self.root, self.lock, intent or self.intent,
                       now=now, lease_seconds=60)

    def finish(self, token, intent=None, *, now=_NOW + 1):
        return advance(self.root, self.lock, intent or self.intent,
                       now=now, lease_token=token, outcome="completed",
                       evidence={"source": "synthetic evidence"})

    def test_scheduled_review_round_trip_does_not_publish_without_confirmation(self):
        claimed = self.claim()
        self.assertEqual(claimed["status"], "leased", claimed)
        ready = advance(
            self.root, self.lock, self.intent, now=_NOW + 1,
            lease_token=claimed["state"]["lease_token"], outcome="evidence_ready",
            evidence={"source": "synthetic evidence"},
        )
        self.assertEqual(ready["status"], "evidence_ready", ready)
        listing = list_review_work(
            self.root, self.lock, now=_NOW + 2, statuses=["evidence_ready"],
        )
        self.assertEqual(listing["status"], "ok", listing)
        self.assertEqual([row["intent"] for row in listing["items"]], [self.intent])
        materials = read_for_review(self.root, self.lock, self.intent, now=_NOW + 2)
        self.assertEqual(materials["status"], "evidence_ready", materials)
        self.assertNotIn("lease_token", materials)
        decision = {
            "verdict": "propose_revision", "rationale": "synthetic structural evidence",
            "proposal": {
                "position_id": self.intent["position_id"], "expected_version": 0,
                "thesis": "fixture thesis", "invalidation": "fixture invalidation",
                "hard_stop": 9.0, "confirmation": "close",
            },
        }
        submit = dict(now=_NOW + 3, basis_digest=materials["basis_digest"], decision=decision)
        plan_path = self.root / _PLAN_FILES["real"]
        recorded = submit_review(self.root, self.lock, self.intent, **submit)
        self.assertEqual(recorded["status"], "recorded", recorded)
        self.assertFalse(recorded["replayed"])
        readback = read_for_review(self.root, self.lock, self.intent, now=_NOW + 4)
        self.assertEqual(readback["assessment"], decision)
        replay = submit_review(self.root, self.lock, self.intent, **submit)
        self.assertTrue(replay["replayed"], replay)
        conflict = submit_review(
            self.root, self.lock, self.intent,
            **dict(submit, decision=dict(decision, rationale="different assessment")),
        )
        self.assertEqual(conflict["status"], "conflict", conflict)
        approval = dict(now=_NOW + 5, review_digest=readback["review_digest"])
        denied = confirm_review_proposal(self.root, self.lock, self.intent, **approval)
        self.assertEqual(denied["status"], "rejected", denied)
        self.assertFalse(plan_path.exists())

        confirmed = confirm_review_proposal(
            self.root, self.lock, self.intent, confirmed=True, **approval,
        )
        self.assertEqual(confirmed["status"], "confirmed", confirmed)
        self.assertEqual(confirmed["plan"]["version"], 1)
        before = plan_path.read_bytes()
        replay = confirm_review_proposal(
            self.root, self.lock, self.intent, confirmed=True,
            **dict(approval, now=_NOW + 6),
        )
        self.assertTrue(replay["replayed"], replay)
        self.assertEqual(replay["plan"], confirmed["plan"])
        self.assertEqual(plan_path.read_bytes(), before)
    def test_two_processes_cannot_both_claim_same_work(self):
        with ProcessPoolExecutor(max_workers=2,
                                 mp_context=multiprocessing.get_context("spawn")) as pool:
            futures = [pool.submit(_claim_in_process, str(self.root), self.intent)
                       for _ in range(2)]
            claims = [future.result(timeout=20) for future in futures]
        self.assertCountEqual(claims, [
            ("leased", True, None),
            ("leased", False, "already_claimed_or_terminal"),
        ])
        entry = self.claim()
        self.assertEqual(entry, {"status": "leased", "reason": "already_claimed_or_terminal"})
        rows = json.loads((self.root / "real_booking_followup_state.json").read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(next(iter(rows.values()))["attempt"], 1)

    def test_plan_revision_invalidates_result_and_allows_fresh_claim(self):
        first = self.claim()
        self.assertEqual(first["basis"]["exit_plan"]["status"], "unconfirmed")
        token = first["state"]["lease_token"]
        stamp = datetime.fromtimestamp(_NOW + 1, timezone.utc).isoformat()
        self.write(_PLAN_FILES["real"], {
            "domain": "real", "position_id": self.position["position_id"],
            "state": "confirmed", "version": 1, "hard_stop": 9,
            "confirmation": "intraday", "confirmed_at": stamp, "effective_at": stamp,
        }, lines=True)
        self.assertEqual(self.finish(token), {
            "status": "conflict", "reason": "followup_basis_changed",
        })
        fresh = self.claim(now=_NOW + 2)
        self.assertEqual(fresh["state"]["attempt"], 2)
        self.assertEqual(fresh["basis"]["exit_plan"]["plan"]["version"], 1)
        self.assertEqual(self.finish(token, now=_NOW + 3)["status"], "conflict")
        self.assertEqual(self.finish(fresh["state"]["lease_token"], now=_NOW + 3)["status"],
                         "completed")

    def test_sale_evaluation_stays_with_original_cycle_after_reopening(self):
        sale = dict(self.intent, event_id="evt.real.sell", work_kind="sale_evaluation")
        self.write_event(sale)
        self.write("trades.json", [self.trade, dict(self.trade, action="sell",
                                                   event_id=sale["event_id"], price=11)])
        closed = dict(self.position, status="closed")
        self.write("positions.json", {"positions": [closed]})
        result = self.claim(sale)
        self.assertEqual(result["basis"]["execution"]["event_id"], "evt.real.sell")
        self.write("positions.json", {"positions": [
            closed, dict(self.position, position_id="pos.real.new"),
        ]})
        done = self.finish(result["state"]["lease_token"], sale)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["state"]["work_key"][2], "pos.real.first")

    def test_discovery_recovers_unclaimed_and_expired_work_read_only(self):
        trace = self.root / "real_lifecycle.jsonl"
        current = json.loads(trace.read_text(encoding="utf-8"))
        legacy = dict(current, event_id="evt.real.legacy")
        legacy.pop("followup_intents")
        second = dict(current, event_id="evt.real.second")
        trace.write_text("".join(json.dumps(row) + "\n"
                                 for row in (legacy, current, second)), encoding="utf-8")
        state_file = self.root / "real_booking_followup_state.json"
        other = dict(self.intent, event_id="evt.real.second")
        self.assertEqual(discover(self.root, self.lock, now=_NOW, limit=1),
                         {"status": "ok", "items": [self.intent], "has_more": True})
        self.assertFalse(state_file.exists())

        first = self.claim()
        before = state_file.read_bytes(), trace.read_bytes()
        restarted = FileLock(str(self.root / "fixture.lock"))
        self.assertEqual(discover(self.root, restarted, now=_NOW + 59),
                         {"status": "ok", "items": [other], "has_more": False})
        self.assertEqual(discover(self.root, restarted, now=_NOW + 60),
                         {"status": "ok", "items": [self.intent, other], "has_more": False})
        self.assertEqual((state_file.read_bytes(), trace.read_bytes()), before)

        self.assertEqual(self.finish(first["state"]["lease_token"])["status"], "completed")
        self.assertEqual(discover(self.root, restarted, now=_NOW + 61),
                         {"status": "ok", "items": [other], "has_more": False})

    def test_discovery_does_not_consume_pending_recovery(self):
        journal = self.root / RealRecoveryStore.JOURNAL
        journal.write_bytes(b"fixture")
        self.assertEqual(discover(self.root, self.lock, now=_NOW),
                         {"status": "blocked", "reason": "ledger_recovery_required"})
        self.assertEqual(journal.read_bytes(), b"fixture")
        self.assertFalse((self.root / "real_booking_followup_state.json").exists())

    def test_closed_holding_is_not_dispatched_again(self):
        self.write("positions.json", {"positions": [dict(self.position, status="closed")]})
        expected = {"status": "not_applicable", "reason": "position_no_longer_active"}
        self.assertEqual(self.claim(), expected)
        self.assertEqual(self.claim(now=_NOW + 61), expected)
        self.assertEqual(discover(self.root, self.lock, now=_NOW + 61),
                         {"status": "ok", "items": [], "has_more": False})

    def test_close_during_review_prevents_saving_active_result(self):
        lease = self.claim()["state"]["lease_token"]
        self.write("positions.json", {"positions": [
            dict(self.position, status="closed"),
            dict(self.position, position_id="pos.real.new"),
        ]})
        self.assertEqual(self.finish(lease), {
            "status": "not_applicable", "reason": "position_no_longer_active",
        })
        state_path = self.root / "real_booking_followup_state.json"
        states = json.loads(state_path.read_text(encoding="utf-8"))
        state, = states.values()
        self.assertEqual(state["status"], "not_applicable")
        self.assertNotIn("evidence", state)
        self.assertNotIn("lease_token", state)
        self.assertEqual(discover(self.root, self.lock, now=_NOW + 61)["items"], [])

    def test_pending_recovery_blocks_without_writing_state(self):
        (self.root / RealRecoveryStore.JOURNAL).write_text("fixture", encoding="utf-8")
        self.assertEqual(self.claim(), {"status": "blocked", "reason": "ledger_recovery_required"})
        self.assertFalse((self.root / "real_booking_followup_state.json").exists())

    def test_autonomous_followup_proposal_respects_ratchet_and_mutual_exclusion(self):
        from sell_exit_plan import confirm_exit_plan
        confirm_exit_plan(
            self.root, self.lock, domain="real", symbol="600000",
            params={
                "position_id": self.intent["position_id"], "expected_version": 0,
                "thesis": "v1 thesis", "invalidation": "v1 invalidation",
                "hard_stop": 9.5, "confirmation": "intraday",
            },
            now=lambda: datetime.fromtimestamp(_NOW - 10, timezone.utc),
        )
        claimed = self.claim()
        advance(
            self.root, self.lock, self.intent, now=_NOW + 1,
            lease_token=claimed["state"]["lease_token"], outcome="evidence_ready",
            evidence={"source": "synthetic evidence"},
        )
        materials = read_for_review(self.root, self.lock, self.intent, now=_NOW + 2)
        decision = {
            "verdict": "propose_revision", "rationale": "raise trailing stop after rally",
            "proposal": {
                "position_id": self.intent["position_id"], "expected_version": 1,
                "thesis": "v2 thesis", "invalidation": "v2 invalidation",
                "hard_stop": 9.8, "confirmation": "intraday",
            },
        }
        submit_review(
            self.root, self.lock, self.intent, now=_NOW + 3,
            basis_digest=materials["basis_digest"], decision=decision,
        )
        readback = read_for_review(self.root, self.lock, self.intent, now=_NOW + 4)
        both = confirm_review_proposal(
            self.root, self.lock, self.intent, now=_NOW + 5,
            review_digest=readback["review_digest"], confirmed=True, autonomous=True,
        )
        self.assertEqual(both["status"], "rejected")
        auto = confirm_review_proposal(
            self.root, self.lock, self.intent, now=_NOW + 5,
            review_digest=readback["review_digest"], autonomous=True,
        )
        self.assertEqual(auto["status"], "confirmed", auto)
        self.assertEqual(auto["plan"]["version"], 2)
        self.assertEqual(auto["plan"]["revision_mode"], "autonomous_ratchet")
        self.assertEqual(auto["plan"]["reason_code"], "daily_review_sync")
        self.assertEqual(auto["plan"]["basis_summary"], "raise trailing stop after rally")
        replay = confirm_review_proposal(
            self.root, self.lock, self.intent, now=_NOW + 6,
            review_digest=readback["review_digest"], autonomous=True,
        )
        self.assertTrue(replay["replayed"])

    def test_autonomous_followup_rejects_lowering_stop_but_human_can_confirm(self):
        from sell_exit_plan import confirm_exit_plan
        confirm_exit_plan(
            self.root, self.lock, domain="real", symbol="600000",
            params={
                "position_id": self.intent["position_id"], "expected_version": 0,
                "thesis": "v1 thesis", "invalidation": "v1 invalidation",
                "hard_stop": 9.5, "confirmation": "intraday",
            },
            now=lambda: datetime.fromtimestamp(_NOW - 10, timezone.utc),
        )
        claimed = self.claim()
        advance(
            self.root, self.lock, self.intent, now=_NOW + 1,
            lease_token=claimed["state"]["lease_token"], outcome="evidence_ready",
            evidence={"source": "synthetic evidence"},
        )
        materials = read_for_review(self.root, self.lock, self.intent, now=_NOW + 2)
        decision = {
            "verdict": "propose_revision", "rationale": "human-approved lower stop",
            "proposal": {
                "position_id": self.intent["position_id"], "expected_version": 1,
                "thesis": "v2 thesis", "invalidation": "v2 invalidation",
                "hard_stop": 9.2, "confirmation": "intraday",
            },
        }
        submit_review(
            self.root, self.lock, self.intent, now=_NOW + 3,
            basis_digest=materials["basis_digest"], decision=decision,
        )
        readback = read_for_review(self.root, self.lock, self.intent, now=_NOW + 4)
        denied = confirm_review_proposal(
            self.root, self.lock, self.intent, now=_NOW + 5,
            review_digest=readback["review_digest"], autonomous=True,
        )
        self.assertEqual(denied["status"], "rejected")
        self.assertEqual(denied["reason"], "autonomous_hard_stop_lowering_forbidden")
        allowed = confirm_review_proposal(
            self.root, self.lock, self.intent, now=_NOW + 6,
            review_digest=readback["review_digest"], confirmed=True,
        )
        self.assertEqual(allowed["status"], "confirmed")
        self.assertEqual(allowed["plan"]["revision_mode"], "human_confirmed")
        self.assertEqual(allowed["plan"]["hard_stop"], 9.2)


if __name__ == "__main__":
    unittest.main()