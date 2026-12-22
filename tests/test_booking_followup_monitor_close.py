"""Monitoring and closing-review contracts with temporary data only."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from filelock import FileLock

import alert_cooldowns
from booking_followup_store import list_review_work
from booking_followup_worker import handle
from exit_plan_monitor import (
    monitoring_basis, monitoring_scope, observed_stop_kind, plan_quote_order_issue,
)
from sell_market_evidence import CHINA


class MonitorAndCloseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lock = FileLock(str(self.root / "fixture.lock"))
        self.position = {
            "symbol": "600000", "status": "active", "position_id": "pos.real.first",
            "entry_date": "2026-12-03", "shares": 200, "cost": 10.1,
            "stop_loss": 8.0, "target": 12.0,
        }

    def test_plan_version_changes_alert_identity_and_old_quote_is_not_used(self):
        start = datetime(2026, 12, 4, 13, 30, tzinfo=CHINA)
        now = start + timedelta(minutes=2)
        first = {
            "domain": "real", "symbol": "600000", "position_id": "pos.real.first",
            "state": "confirmed", "version": 1, "confirmation": "close",
            "hard_stop": 9.0, "confirmed_at": start.isoformat(), "effective_at": start.isoformat(),
        }
        second_at = start + timedelta(minutes=1)
        second = dict(first, version=2, hard_stop=9.2,
                      confirmed_at=second_at.isoformat(), effective_at=second_at.isoformat())
        source = {"status": "ok", "rows": [first, second]}
        before = monitoring_basis(self.position, source, domain="real", as_of=start)
        current = monitoring_basis(self.position, source, domain="real", as_of=now)
        self.assertEqual((before["version"], current["version"], current["stop_loss"]), (1, 2, 9.2))
        self.assertEqual(plan_quote_order_issue(current, start.isoformat(), as_of=now),
                         "quote_precedes_plan")
        self.assertEqual(plan_quote_order_issue(current, None, as_of=now),
                         "quote_or_plan_time_unverified")
        self.assertIsNone(plan_quote_order_issue(current, now.isoformat(), as_of=now))
        self.assertEqual(observed_stop_kind(current), "触及计划止损线（待收盘确认）")
        alert = {"code": "600000", "position": True, "price": 8.9,
                 "anomaly_types": [observed_stop_kind(current)]}
        old, = alert_cooldowns.plan_alert_events(
            alert, {}, position=self.position, monitoring=before, now=start)
        new, = alert_cooldowns.plan_alert_events(
            alert, {}, position=self.position, monitoring=current, now=now)
        self.assertNotEqual(old["event_id"], new["event_id"])
        with patch.object(alert_cooldowns, "ALERT_COOLDOWNS_PATH", self.root / "alerts.json"):
            reserved = alert_cooldowns.reserve_delivery(
                [old, new], "email", now=now,
                is_current=lambda event: event["scope"] == monitoring_scope(self.position, current),
            )
        self.assertEqual(reserved["status"], "reserved", reserved)
        self.assertEqual(reserved["event_ids"], [new["event_id"]])
        self.assertEqual(reserved["decisions"][old["event_id"]], "stale")
        unavailable = monitoring_basis(
            self.position, {"status": "unavailable"}, domain="real", as_of=now)
        self.assertEqual((unavailable["status"], unavailable["stop_loss"]), ("unavailable", None))

    def test_close_seed_accounts_for_every_holding_without_duplicate_work(self):
        positions = [self.position, dict(self.position, symbol="000001",
                                         position_id="pos.real.second")]
        (self.root / "positions.json").write_text(
            json.dumps({"positions": positions}), encoding="utf-8")
        now = datetime(2026, 12, 4, 21, 5, tzinfo=CHINA)

        def seed(shenzhen_verified):
            def calendar(symbol, *, as_of, lookahead_days):
                self.assertEqual(lookahead_days, 0)
                if symbol == "000001" and not shenzhen_verified:
                    return {"status": "unknown"}
                exchange = "SSE" if symbol == "600000" else "SZSE"
                return {"status": "ok", "exchange": exchange, "flags": {as_of.date(): True}}
            return handle({"op": "seed_close"}, root=self.root, lock=self.lock,
                          now=now.timestamp(), calendar=calendar)

        first = seed(False)
        self.assertEqual(first["status"], "ok", first)
        self.assertEqual(first["active_count"], 2)
        self.assertEqual(first["queued"], 1)
        self.assertEqual([item["status"] for item in first["items"]],
                         ["queued", "needs_review"])
        second = seed(True)
        self.assertEqual(second["queued"], 1, second)
        self.assertEqual(seed(True)["queued"], 0)
        rows = list_review_work(self.root, self.lock, now=now.timestamp())
        self.assertEqual(rows["status"], "ok", rows)
        self.assertEqual(rows["matched"], 2)
        self.assertEqual({row["trade_date"] for row in rows["items"]}, {"2026-12-04"})
        self.assertEqual({row["status"] for row in rows["items"]}, {"pending"})
        self.assertFalse((self.root / "trades.json").exists())

    def test_late_close_is_retried_only_on_its_trade_date_with_a_cap(self):
        other = dict(self.position, position_id="pos.real.second", symbol="600001")
        for name, value in (
            ("positions.json", {"positions": [self.position, other]}),
            ("trades.json", []),
            ("account.json", {"available_cash": 1000, "total_capital": 1000}),
        ):
            (self.root / name).write_text(json.dumps(value), encoding="utf-8")
        now = datetime(2026, 12, 4, 21, 5, tzinfo=CHINA).timestamp()

        def worker(op, instant, **params):
            return handle({"op": op, **params}, root=self.root, lock=self.lock, now=instant)

        def calendar(symbol, *, as_of, lookahead_days):
            return {"status": "ok", "exchange": "SSE" if symbol == "600000" else "SZSE",
                    "flags": {as_of.date(): True}}

        seeded = handle({"op": "seed_close"}, root=self.root, lock=self.lock,
                        now=now, calendar=calendar)
        self.assertEqual(seeded["status"], "ok", seeded)
        self.assertEqual(seeded["queued"], 2, seeded)
        first, second = [row["intent"] for row in seeded["items"]]

        def collect_at(intent, instant, *, ready=False):
            claim = worker("claim", instant, intent=intent)
            self.assertEqual(claim["status"], "leased", claim)
            payload = ({"outcome": "evidence_ready", "evidence": {
                "source": "synthetic official close", "trade_date": "2026-12-04"}}
                if ready else {"outcome": "needs_review",
                               "reason": "target_day_official_close_unverified"})
            result = worker("finish", instant + 1, intent=intent,
                            lease_token=claim["state"]["lease_token"], **payload)
            self.assertEqual(result["status"], payload["outcome"], result)
            return claim["state"]["attempt"]

        self.assertEqual(collect_at(first, now), 1)
        self.assertEqual(collect_at(second, now), 1)
        self.assertEqual(worker("discover", now + 300)["items"], [])
        self.assertEqual(worker("claim", now + 300, intent=first)["status"], "needs_review")
        self.assertCountEqual(worker("discover", now + 301)["items"], [first, second])
        self.assertEqual(collect_at(first, now + 301, ready=True), 2)
        self.assertEqual(worker("discover", now + 302)["items"], [second])
        self.assertEqual(collect_at(second, now + 301), 2)
        self.assertEqual(collect_at(second, now + 602), 3)
        next_trade_day = datetime(2026, 12, 7, 21, 5, tzinfo=CHINA).timestamp()
        self.assertEqual(worker("discover", next_trade_day)["items"], [])
        self.assertEqual(worker("claim", next_trade_day, intent=second)["status"], "needs_review")
        self.assertEqual(collect_at(second, now + 903), 4)
        self.assertEqual(worker("discover", now + 1204)["items"], [])
        self.assertEqual(worker("claim", now + 1204, intent=second)["status"], "needs_review")