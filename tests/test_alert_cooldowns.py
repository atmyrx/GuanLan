"""Alert cooldown semantics; synthetic data, no network, temp dirs only."""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

import alert_cooldowns as ac


class AlertCooldownJudgeTests(unittest.TestCase):
    """Pure decision matrix over judge_alert_cooldown."""

    def judge(self, alert, ledger, now):
        return ac.judge_alert_cooldown(alert, ledger, now=now)

    def test_medium_never_pushes(self):
        alert = {"severity": "medium", "code": "600000", "anomaly_types": ["高换手率"]}
        decision = self.judge(alert, {}, datetime(2026, 11, 16, 10, 0))
        self.assertFalse(decision["should_notify"])

    def test_first_occurrence_always_notifies(self):
        alert = {"severity": "critical", "code": "600000", "position": True,
                 "anomaly_types": ["触发止损"], "price": 10.0}
        decision = self.judge(alert, {}, datetime(2026, 11, 16, 10, 0))
        self.assertTrue(decision["should_notify"])

    def test_critical_cooled_within_window(self):
        now = datetime(2026, 11, 16, 10, 30)
        ledger = {"position|600000|触发止损": {
            "sent_at": (now - timedelta(minutes=20)).isoformat(timespec="seconds"),
            "last_price": 10.0}}
        alert = {"severity": "critical", "code": "600000", "position": True,
                 "anomaly_types": ["触发止损"], "price": 10.05}
        decision = self.judge(alert, ledger, now)
        self.assertFalse(decision["should_notify"])
        self.assertIn("cooling", decision["cooldown_reason"])

    def test_critical_deterioration_breaks_cooldown(self):
        now = datetime(2026, 11, 16, 10, 30)
        ledger = {"position|600000|触发止损": {
            "sent_at": (now - timedelta(minutes=20)).isoformat(timespec="seconds"),
            "last_price": 10.0}}
        alert = {"severity": "critical", "code": "600000", "position": True,
                 "anomaly_types": ["触发止损"], "price": 9.5}
        decision = self.judge(alert, ledger, now)
        self.assertTrue(decision["should_notify"])
        self.assertIn("deterioration", decision["cooldown_reason"])

    def test_critical_new_trade_date_repushes(self):
        ledger = {"position|600000|触发止损": {
            "sent_at": "2026-11-15T14:50:00", "last_price": 10.0}}
        alert = {"severity": "critical", "code": "600000", "position": True,
                 "anomaly_types": ["触发止损"], "price": 10.0}
        decision = self.judge(alert, ledger, datetime(2026, 11, 16, 9, 40))
        self.assertTrue(decision["should_notify"])
        self.assertEqual(decision["cooldown_reason"], "new_trade_date")

    def test_high_same_halfsession_suppressed(self):
        now = datetime(2026, 11, 16, 10, 40)
        ledger = {"position|600000|接近止损": {
            "sent_at": (now - timedelta(minutes=10)).isoformat(timespec="seconds"),
            "session": "20261116-AM"}}
        alert = {"severity": "high", "code": "600000", "position": True,
                 "anomaly_types": ["接近止损"], "price": 10.0}
        decision = self.judge(alert, ledger, now)
        self.assertFalse(decision["should_notify"])

    def test_high_new_halfsession_notifies(self):
        ledger = {"position|600000|接近止损": {
            "sent_at": "2026-11-16T10:30:00", "session": "20261116-AM"}}
        alert = {"severity": "high", "code": "600000", "position": True,
                 "anomaly_types": ["接近止损"], "price": 10.0}
        decision = self.judge(alert, ledger, datetime(2026, 11, 16, 13, 30))
        self.assertTrue(decision["should_notify"])

    def test_corrupt_sent_at_repushes(self):
        ledger = {"position|600000|触发止损": {"sent_at": "not-a-date"}}
        alert = {"severity": "critical", "code": "600000", "position": True,
                 "anomaly_types": ["触发止损"], "price": 10.0}
        decision = self.judge(alert, ledger, datetime(2026, 11, 16, 10, 0))
        self.assertTrue(decision["should_notify"])

    def test_watchlist_domain_keyed_separately(self):
        ledger = {"watchlist|600000|涨跌停逼近": {
            "sent_at": "2026-11-16T09:40:00", "session": "20261116-AM"}}
        alert = {"severity": "high", "code": "600000", "position": False,
                 "anomaly_types": ["涨跌停逼近"], "price": 10.0}
        decision = self.judge(alert, ledger, datetime(2026, 11, 16, 10, 0))
        self.assertFalse(decision["should_notify"])
        position_alert = dict(alert, position=True, anomaly_types=["接近止损"])
        decision2 = self.judge(position_alert, ledger, datetime(2026, 11, 16, 10, 0))
        self.assertTrue(decision2["should_notify"])


class AlertCooldownLedgerTests(unittest.TestCase):
    """Ledger IO against a temp dir; production path never touched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self._original_path = ac.ALERT_COOLDOWNS_PATH
        ac.ALERT_COOLDOWNS_PATH = str(self.root / "alert_cooldowns.json")
        self.addCleanup(self._restore)

    def _restore(self):
        ac.ALERT_COOLDOWNS_PATH = self._original_path

    def test_missing_ledger_reads_empty_without_warning(self):
        data, warning = ac.read_alert_cooldowns()
        self.assertEqual(data, {})
        self.assertIsNone(warning)

    def test_damaged_ledger_degrades_with_warning(self):
        (self.root / "alert_cooldowns.json").write_text(
            "{corrupted", encoding="utf-8")
        data, warning = ac.read_alert_cooldowns()
        self.assertEqual(data, {})
        self.assertIsNotNone(warning)

    def test_register_ack_then_judge_suppresses(self):
        key = ac.register_ack("position", "600000", "触发止损", price=10.0,
                              now=datetime(2026, 11, 16, 9, 40))
        self.assertEqual(key, "position|600000|触发止损")
        ledger, _ = ac.read_alert_cooldowns()
        alert = {"severity": "critical", "code": "600000", "position": True,
                 "anomaly_types": ["触发止损"], "price": 10.05}
        decision = ac.judge_alert_cooldown(
            alert, ledger, now=datetime(2026, 11, 16, 10, 0))
        self.assertFalse(decision["should_notify"])

    def test_invalidate_removes_only_symbol_domain(self):
        ac.register_ack("position", "600000", "触发止损",
                        now=datetime(2026, 11, 16, 9, 40))
        ac.register_ack("watchlist", "600000", "涨跌停逼近",
                        now=datetime(2026, 11, 16, 9, 40))
        removed = ac.invalidate_symbol_cooldowns("600000", domain="position")
        self.assertEqual(removed, 1)
        remaining, _ = ac.read_alert_cooldowns()
        self.assertNotIn("position|600000|触发止损", remaining)
        self.assertIn("watchlist|600000|涨跌停逼近", remaining)

    def test_full_close_invalidates_both_domains(self):
        ac.register_ack("position", "600000", "触发止损",
                        now=datetime(2026, 11, 16, 9, 40))
        ac.register_ack("watchlist", "600000", "涨跌停逼近",
                        now=datetime(2026, 11, 16, 9, 40))
        removed = ac.invalidate_symbol_cooldowns("600000")
        self.assertEqual(removed, 2)
        self.assertEqual(ac.read_alert_cooldowns()[0], {})


    def test_composite_alert_retries_only_failed_channel_and_stop_is_independent(self):
        now = datetime(2026, 11, 23, 13, 4)
        holding = {"position_id": "fixture.gujia", "risk_version": 0,
                   "stop_loss": 25.35, "target": 26.30}
        alert = {"code": "603816", "position": True, "severity": "high",
                 "price": 25.52, "anomaly_types": ["接近止损", "接近目标"]}
        events = ac.plan_alert_events(alert, {}, position=holding, now=now)
        self.assertEqual(len(events), 2)
        current = lambda event: event["scope"] == ac.position_scope(holding)
        email = ac.reserve_delivery(events, "email", is_current=current, now=now)
        wecom = ac.reserve_delivery(events, "wecom", is_current=current, now=now)
        self.assertEqual(len(email["event_ids"]), 2)
        self.assertEqual(len(wecom["event_ids"]), 2)
        self.assertEqual(ac.reserve_delivery(events, "email", is_current=current, now=now)
                         ["status"], "not_reserved")
        ac.acknowledge_delivery("email", email["attempt_id"], "delivered",
                                is_current=current, now=now)
        ac.acknowledge_delivery("wecom", wecom["attempt_id"], "unknown",
                                is_current=current, now=now)
        ledger, warning = ac.read_alert_cooldowns()
        self.assertIsNone(warning)
        before = (self.root / "alert_cooldowns.json").read_bytes()
        same = ac.acknowledge_delivery("email", email["attempt_id"], "delivered",
                                       is_current=current, now=now + timedelta(minutes=1))
        self.assertEqual(same["status"], "already_recorded")
        self.assertEqual((self.root / "alert_cooldowns.json").read_bytes(), before)
        for event in ac.plan_alert_events(alert, ledger, position=holding, now=now):
            self.assertEqual(event["channels"], {"email": "cooldown", "wecom": "reconcile"})
        ac.acknowledge_delivery("wecom", wecom["attempt_id"], "failed",
                                is_current=current, now=now)
        ledger, _ = ac.read_alert_cooldowns()
        for event in ac.plan_alert_events(alert, ledger, position=holding, now=now):
            self.assertEqual(event["channels"], {"email": "cooldown", "wecom": "send"})
        escalated = dict(alert, severity="critical", price=25.3,
                         anomaly_types=["风控参数缺失", "触发止损"])
        stop = next(e for e in ac.plan_alert_events(escalated, ledger, position=holding, now=now)
                    if e["kind"] == "触发止损")
        self.assertEqual(stop["channels"], {"email": "send", "wecom": "send"})

    def test_expired_event_cannot_reserve_or_write(self):
        from datetime import timedelta

        now = datetime(2026, 12, 4, 13, 40)
        event, = ac.plan_alert_events(
            {"code": "600000", "anomaly_types": ["涨跌停逼近"], "price": 10},
            {}, now=now)
        before = ac.read_alert_cooldowns()
        with self.assertRaisesRegex(ValueError, "observation expired"):
            ac.reserve_delivery([event], "email", is_current=lambda _: True,
                                now=now + timedelta(seconds=301))
        self.assertEqual(ac.read_alert_cooldowns(), before)

    def test_unknown_delivery_returns_original_attempt_without_resending(self):
        from datetime import timedelta

        now = datetime(2026, 12, 4, 13, 40)
        event, = ac.plan_alert_events(
            {"code": "600000", "anomaly_types": ["涨跌停逼近"], "price": 10},
            {}, now=now)
        current = lambda _: True
        first = ac.reserve_delivery([event], "email", is_current=current, now=now)
        self.assertEqual(first["status"], "reserved", first)
        for mark_unknown in (False, True):
            if mark_unknown:
                reply = ac.acknowledge_delivery(
                    "email", first["attempt_id"], "unknown", is_current=current,
                    now=now + timedelta(seconds=1))
                self.assertEqual(reply["status"], "recorded", reply)
            before = ac.read_alert_cooldowns()
            retry = ac.reserve_delivery(
                [event], "email", is_current=current, now=now + timedelta(seconds=2))
            self.assertEqual(retry["status"], "not_reserved", retry)
            self.assertEqual(retry["decisions"], {event["event_id"]: "reconcile"})
            self.assertEqual(retry["pending_attempts"], {event["event_id"]: first["attempt_id"]})
            self.assertEqual(ac.read_alert_cooldowns(), before)
        other = ac.reserve_delivery(
            [event], "wecom", is_current=current, now=now + timedelta(seconds=3))
        self.assertEqual(other["status"], "reserved", other)
        self.assertNotEqual(other["attempt_id"], first["attempt_id"])
    def test_late_delivery_receipt_does_not_cool_changed_holding(self):
        now = datetime(2026, 11, 23, 13, 4)
        holding = {"position_id": "fixture.gujia", "risk_version": 0,
                   "stop_loss": 25.35, "target": 26.30}
        alert = {"code": "603816", "position": True, "severity": "critical",
                 "price": 25.3, "anomaly_types": ["触发止损"]}
        current = lambda event: event["scope"] == ac.position_scope(holding)
        old = ac.plan_alert_events(alert, {}, position=holding, now=now)
        attempt = ac.reserve_delivery(old, "email", is_current=current, now=now)
        holding["risk_version"] = 2
        receipt = ac.acknowledge_delivery("email", attempt["attempt_id"], "delivered",
                                          is_current=current, now=now)
        self.assertEqual(receipt["cooldowns_started"], 0)
        ledger, _ = ac.read_alert_cooldowns()
        self.assertEqual(ledger[old[0]["event_id"] + "|email"]["delivery_status"], "delivered")
        new = ac.plan_alert_events(alert, ledger, position=holding, now=now)
        self.assertNotEqual(new[0]["event_id"], old[0]["event_id"])
        self.assertEqual(new[0]["channels"]["email"], "send")

    def test_signal_nature_headers_and_mixed_batch_priority(self):
        now = datetime(2026, 12, 23, 9, 45)
        wl_event, = ac.plan_alert_events(
            {"code": "002142", "anomaly_types": ["放量突破MA20"], "price": 24.5},
            {}, now=now,
        )
        self.assertEqual(wl_event["signal_nature"], "watchlist_technical_observation")
        self.assertIn("非买入建议", wl_event["signal_header"])
        wl_res = ac.reserve_delivery([wl_event], "email", is_current=lambda _: True, now=now)
        self.assertEqual(wl_res["status"], "reserved")
        self.assertIn("🟡", wl_res["recommended_first_line"])
        self.assertEqual(len(wl_res["signal_guidance"]), 1)

        holding = {"position_id": "pos.real.1", "risk_version": 0, "stop_loss": 10.0, "target": 12.0}
        pos_watch, = ac.plan_alert_events(
            {"code": "601298", "position": True, "severity": "high",
             "price": 11.9, "anomaly_types": ["接近目标"]},
            {}, position=holding, now=now,
        )
        self.assertEqual(pos_watch["signal_nature"], "position_plan_watch_review")
        self.assertIn("🛡️", pos_watch["signal_header"])

        pos_target, = ac.plan_alert_events(
            {"code": "601298", "position": True, "severity": "critical",
             "price": 12.1, "anomaly_types": ["触发目标"]},
            {}, position=holding, now=now,
        )
        self.assertEqual(pos_target["signal_nature"], "position_target_reached_review")
        self.assertIn("🟠", pos_target["signal_header"])

        pos_stop, = ac.plan_alert_events(
            {"code": "601298", "position": True, "severity": "critical",
             "price": 9.9, "anomaly_types": ["触发止损"]},
            {}, position=holding, now=now,
        )
        self.assertEqual(pos_stop["signal_nature"], "position_hard_stop_alert")
        self.assertIn("🔴", pos_stop["signal_header"])

        mixed = ac.reserve_delivery(
            [wl_event, pos_watch, pos_target, pos_stop],
            "wecom", is_current=lambda _: True, now=now,
        )
        self.assertEqual(mixed["status"], "reserved")
        self.assertEqual(mixed["recommended_first_line"], pos_stop["signal_header"])
        self.assertEqual(len(mixed["signal_guidance"]), 4)

        entry_met = ac.reserve_delivery(
            None, "email", is_current=lambda _: True, now=now,
            entry_review={
                "symbol": "600000", "valid_on": "2026-12-23", "judgment_id": "j.1",
                "price": 10.2, "observed_at": "2026-12-23T09:44:30+08:00",
                "source": "tencent", "review_state": "conditions_met",
            },
        )
        self.assertEqual(entry_met["status"], "reserved")
        self.assertIn("🎯", entry_met["recommended_first_line"])

        entry_price = ac.reserve_delivery(
            None, "wecom", is_current=lambda _: True, now=now,
            entry_review={
                "symbol": "600001", "valid_on": "2026-12-23", "judgment_id": "j.2",
                "price": 10.2, "observed_at": "2026-12-23T09:44:30+08:00",
                "source": "tencent", "review_state": "price_only",
            },
        )
        self.assertEqual(entry_price["status"], "reserved")
        self.assertIn("🟠", entry_price["recommended_first_line"])


if __name__ == "__main__":
    unittest.main()