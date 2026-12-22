"""Booking-to-review replay using only synthetic executions in temporary books."""
import unittest

import test_confirmed_fill_transaction as fixture
from booking_followup_store import list_review_work, read_for_review, submit_review
from booking_followup_worker import handle


class BookingFollowupLifecycle(unittest.TestCase):
    setUp = fixture.ConfirmedFillTransaction.setUp
    fill = fixture.ConfirmedFillTransaction.fill
    book = fixture.ConfirmedFillTransaction.book
    read = fixture.ConfirmedFillTransaction.read
    snapshot = fixture.ConfirmedFillTransaction.snapshot

    def test_import_replay_failed_collection_and_reopen_preserve_old_reviews(self):
        now = fixture.NOW.timestamp()

        def worker(op, instant, **fields):
            return handle({"op": op, **fields}, root=self.root, lock=self.lock, now=instant)

        def booked(sequence, side, shares, day, minute, price):
            fill = self.fill(
                request_id=f"fixture.linkage.{sequence}",
                execution_id=f"linkage-{sequence}",
                side=side, shares=shares, price=price,
                executed_at=f"{day}T09:{minute}:00+08:00",
            )
            receipt = self.book(fill)
            self.assertEqual(receipt["booking_status"], "booked", receipt)
            self.assertTrue(receipt["event_id"])
            self.assertTrue(receipt["position_id"])
            return fill, receipt

        buy, initial = booked(1, "buy", 200, "2026-10-29", "35", "10")
        cycle = initial["position_id"]
        intent = {
            "domain": "real", "event_id": initial["event_id"],
            "position_id": cycle, "work_kind": "initial_exit_plan_review",
        }
        lifecycle = self.root / "real_lifecycle.jsonl"
        committed = self.snapshot(), lifecycle.read_bytes()
        replay = self.book(buy)
        self.assertIn(replay["booking_status"], ("booked", "duplicate"))
        self.assertEqual((self.snapshot(), lifecycle.read_bytes()), committed)
        self.assertIn(intent, worker("discover", now)["items"])

        claim = worker("claim", now, intent=intent)
        self.assertEqual(claim["status"], "leased", claim)
        failed = worker(
            "finish", now + 1, intent=intent,
            lease_token=claim["state"]["lease_token"],
            outcome="needs_review", reason="fixture_market_timeout",
        )
        self.assertEqual(failed["status"], "needs_review", failed)
        self.assertEqual((self.snapshot(), lifecycle.read_bytes()), committed)

        _, increase = booked(2, "buy", 200, "2026-10-30", "35", "10.50")
        partial, first = booked(3, "sell", 100, "2026-11-02", "35", "12")
        _, second = booked(4, "sell", 100, "2026-11-02", "36", "12.10")
        _, final = booked(5, "sell", 200, "2026-11-02", "37", "11.80")
        _, reopen = booked(6, "buy", 100, "2026-11-02", "38", "11.70")
        self.assertTrue(all(row["position_id"] == cycle for row in
                            (increase, first, second, final)))
        self.assertNotEqual(reopen["position_id"], cycle)
        self.assertEqual(len(self.read("trades")), 6)
        active = [p for p in self.read("positions")["positions"] if p["status"] == "active"]
        self.assertEqual([(p["position_id"], p["shares"]) for p in active],
                         [(reopen["position_id"], 100)])
        committed = self.snapshot(), lifecycle.read_bytes()
        self.assertIn(self.book(partial)["booking_status"], ("booked", "duplicate"))
        self.assertEqual((self.snapshot(), lifecycle.read_bytes()), committed)

        listing = list_review_work(self.root, self.lock, now=now + 2)
        self.assertEqual(listing["status"], "ok", listing)
        historical = [row["intent"] for row in listing["items"] if row["intent"]["work_kind"]
                      in ("sale_evaluation", "closed_position_review")]
        self.assertCountEqual(
            [(row["event_id"], row["work_kind"], row["position_id"]) for row in historical],
            [(r["event_id"], "sale_evaluation", cycle) for r in (first, second, final)]
            + [(final["event_id"], "closed_position_review", cycle)],
        )
        for offset, item in enumerate(historical):
            with self.subTest(item=item):
                clock = now + 10 + offset * 10
                claimed = worker("claim", clock, intent=item)
                self.assertEqual(claimed["status"], "leased", claimed)
                basis = claimed["basis"]
                if item["work_kind"] == "sale_evaluation":
                    self.assertEqual(basis["execution"]["event_id"], item["event_id"])
                    self.assertEqual(basis["execution"]["position_id"], cycle)
                else:
                    self.assertEqual(basis["position"]["status"], "closed")
                    self.assertEqual(len(basis["executions"]), 5)
                    self.assertTrue(all(row["position_id"] == cycle for row in basis["executions"]))
                prepared = worker(
                    "finish", clock + 1, intent=item,
                    lease_token=claimed["state"]["lease_token"], outcome="evidence_ready",
                    evidence={"fixture_event_id": item["event_id"]},
                )
                self.assertEqual(prepared["status"], "evidence_ready", prepared)
                material = read_for_review(self.root, self.lock, item, now=clock + 2)
                self.assertEqual(material["status"], "evidence_ready", material)
                decision = {"verdict": "evaluated", "rationale": "Synthetic execution verified",
                            "plan_adherence": "unknown", "lesson": "Do not infer an absent plan"}
                recorded = submit_review(self.root, self.lock, item, now=clock + 3,
                                         basis_digest=material["basis_digest"], decision=decision)
                self.assertEqual(recorded["status"], "recorded", recorded)
                saved = read_for_review(self.root, self.lock, item, now=clock + 4)
                self.assertEqual(saved["assessment"], decision)
        self.assertEqual((self.snapshot(), lifecycle.read_bytes()), committed)

        import json as _json

        def archived_reviews():
            path = self.root / "reviews.jsonl"
            if not path.exists():
                return []
            return [_json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                    if line.strip()]

        reviews = [row for row in archived_reviews()
                   if row.get("domain") == "real" and row.get("position_id") == cycle]
        self.assertEqual(len(reviews), 1, reviews)
        archived = reviews[0]
        self.assertEqual(archived["position_id"], cycle)
        adherence = archived.get("plan_adherence")
        if adherence is None:
            adherence = archived["process_evaluation"]["plan_adherence"]
        self.assertEqual(adherence, "unknown")
        # 5 fills in this cycle: buy 200@10, buy 200@10.50, sell 100@12,
        # sell 100@12.10, sell 200@11.80 -> the engine books realized pnl per sell.
        self.assertEqual(archived["facts_digest"]["execution_history_complete"], True)
        self.assertIsNotNone(archived["facts_digest"]["net_pnl"])
        self.assertEqual(archived["facts_digest"]["net_pnl"], 645.0)
        self.assertEqual(archived["quadrant"], None)
        reopened = [row for row in self.read("positions")["positions"]
                    if row["position_id"] == reopen["position_id"]]
        self.assertEqual([(row["status"], row["shares"]) for row in reopened],
                         [("active", 100)])
        self.assertEqual((self.snapshot(), lifecycle.read_bytes()), committed)
        listing = list_review_work(self.root, self.lock, now=clock + 5)
        closed_rows = [row for row in listing["items"]
                       if row["intent"]["work_kind"] == "closed_position_review"]
        self.assertEqual([row["archive"]["status"] for row in closed_rows], ["recorded"])
        from booking_followup_store import retry_closed_review_archive

        again = retry_closed_review_archive(self.root, self.lock, item, now=clock + 6)
        self.assertEqual(again["status"], "already_recorded", again)
        self.assertEqual(len([row for row in archived_reviews()
                             if row.get("position_id") == cycle]), 1)
        self.assertEqual((self.snapshot(), lifecycle.read_bytes()), committed)