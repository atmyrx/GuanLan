"""Validate private worker routing without accessing a ledger."""
import unittest
from unittest.mock import patch, sentinel

from booking_followup_worker import handle


class BookingFollowupWorkerTests(unittest.TestCase):
    def setUp(self):
        self.intent = {
            "domain": "real",
            "event_id": "evt.real.fixture",
            "position_id": "pos.real.fixture",
            "work_kind": "initial_exit_plan_review",
        }
        self.context = {"root": sentinel.root, "lock": sentinel.lock, "now": 100}

    def test_discover_uses_host_context_and_fixed_limit(self):
        with patch("booking_followup_worker.discover", return_value=sentinel.reply) as read:
            self.assertIs(handle({"op": "discover"}, **self.context), sentinel.reply)
            read.assert_called_once_with(sentinel.root, sentinel.lock, now=100, limit=16)

    def test_claim_and_finish_route_to_existing_store(self):
        with patch("booking_followup_worker.advance", return_value=sentinel.reply) as advance:
            self.assertIs(handle({"op": "claim", "intent": self.intent}, **self.context),
                          sentinel.reply)
            advance.assert_called_once_with(sentinel.root, sentinel.lock, self.intent,
                                            now=100, lease_seconds=300)
            advance.reset_mock()
            evidence = {"source": "synthetic"}
            request = {"op": "finish", "intent": self.intent, "lease_token": "a" * 32,
                       "outcome": "completed", "evidence": evidence}
            self.assertIs(handle(request, **self.context), sentinel.reply)
            advance.assert_called_once_with(sentinel.root, sentinel.lock, self.intent,
                                            now=100, lease_token="a" * 32,
                                            outcome="completed", reason=None,
                                            evidence=evidence)

    def test_invalid_requests_do_not_enter_storage(self):
        finish = {"op": "finish", "intent": self.intent,
                  "lease_token": "a" * 32, "outcome": "completed"}
        requests = [
            None, [], {"op": "publish_plan"},
            {"op": "discover", "root": "alternate"},
            {"op": "discover", "limit": 999},
            {"op": "claim", "intent": self.intent, "lock": "alternate"},
            {"op": "claim", "intent": self.intent, "now": 0},
            {"op": "claim", "intent": dict(self.intent, symbol="600000")},
            {"op": "claim", "intent": dict(self.intent, event_id="a" * 129)},
            dict(finish, lease_token="short"),
            dict(finish, outcome="confirmed"),
            dict(finish, outcome="needs_review", evidence={"source": "synthetic"}),
        ]
        with patch("booking_followup_worker.discover") as read, \
                patch("booking_followup_worker.advance") as advance:
            for request in requests:
                with self.subTest(request=request):
                    self.assertEqual(handle(request, **self.context)["status"], "rejected")
            read.assert_not_called()
            advance.assert_not_called()


if __name__ == "__main__":
    unittest.main()