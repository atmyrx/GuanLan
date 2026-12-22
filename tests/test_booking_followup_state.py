"""Pure-state tests: no host, network or production ledger access."""
import copy
import unittest

from booking_followup_state import claim, finish, work_key


class BookingFollowupStateTests(unittest.TestCase):
    def setUp(self):
        self.intent = {
            "domain": "real", "event_id": "evt.real.fixture",
            "position_id": "pos.real.fixture", "symbol": "600000",
            "work_kind": "initial_exit_plan_review",
        }

    def test_busy_then_expired_lease_can_be_reclaimed(self):
        first = claim(self.intent, None, now=100, lease_seconds=10)
        original = copy.deepcopy(first)
        self.assertIsNone(claim(self.intent, first, now=109, lease_seconds=10))
        second = claim(self.intent, first, now=110, lease_seconds=10)
        self.assertEqual(first, original)
        self.assertEqual(second["work_key"], first["work_key"])
        self.assertEqual(second["attempt"], 2)
        self.assertNotEqual(second["lease_token"], first["lease_token"])
        self.assertEqual(second["expires_at"], 120)

    def test_expired_or_replaced_attempt_cannot_write_back(self):
        first = claim(self.intent, None, now=100, lease_seconds=10)
        second = claim(self.intent, first, now=110, lease_seconds=10)
        for state in (first, second):
            self.assertIsNone(finish(
                self.intent, state, lease_token=first["lease_token"],
                now=111, status="completed"))
        done = finish(self.intent, second, lease_token=second["lease_token"],
                      now=112, status="completed")
        self.assertEqual(done["status"], "completed")
        self.assertNotIn("lease_token", done)
        self.assertIsNone(claim(self.intent, done, now=200, lease_seconds=10))
        self.assertIsNone(finish(self.intent, done, lease_token=second["lease_token"],
                                 now=113, status="completed"))

    def test_needs_review_keeps_reason_and_does_not_loop(self):
        state = claim(self.intent, None, now=100, lease_seconds=10)
        with self.assertRaises(ValueError):
            finish(self.intent, state, lease_token=state["lease_token"],
                   now=101, status="needs_review")
        result = finish(self.intent, state, lease_token=state["lease_token"],
                        now=101, status="needs_review", reason="quote_unverified")
        self.assertEqual(result["reason"], "quote_unverified")
        self.assertIsNone(claim(self.intent, result, now=200, lease_seconds=10))

    def test_work_identity_is_not_the_ticker(self):
        state = claim(self.intent, None, now=100, lease_seconds=10)
        for changes in ({"domain": "paper"}, {"event_id": "evt.real.other"},
                        {"position_id": "pos.real.reopened"},
                        {"work_kind": "increased_position_review"}):
            with self.subTest(changes=changes):
                other = dict(self.intent, **changes)
                self.assertNotEqual(work_key(other), work_key(self.intent))
                with self.assertRaises(ValueError):
                    claim(other, state, now=101, lease_seconds=10)
                self.assertIsNone(finish(other, state, lease_token=state["lease_token"],
                                         now=101, status="completed"))

    def test_invalid_clock_or_lease_fails_closed(self):
        for bad in (True, -1, float("nan"), float("inf")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                claim(self.intent, None, now=bad, lease_seconds=10)
        with self.assertRaises(ValueError):
            claim(self.intent, None, now=100, lease_seconds=0)
        state = claim(self.intent, None, now=100, lease_seconds=10)
        self.assertIsNone(finish(self.intent, state, lease_token=state["lease_token"],
                                 now=99, status="completed"))


if __name__ == "__main__":
    unittest.main()