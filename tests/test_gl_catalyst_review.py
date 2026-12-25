# -*- coding: utf-8 -*-
"""GL-CAT-01..04 isolated Python acceptance tests (CAT-T01..T11)."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
from filelock import FileLock

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from booking_followup_store import _LEDGER_NAMES, advance, confirm_review_proposal, read_for_review, submit_review  # noqa: E402
from gl_catalyst_review import (  # noqa: E402
    LEDGER_FILE,
    WAKEUP_STATE_FILE,
    ack_due_wakeup,
    catalyst_review_command,
    claim_due_wakeup,
    fold_catalyst_reviews,
    summarize_position_catalysts,
)
from gl_daily_pack import build_daily_pack  # noqa: E402
from real_ledger import REAL_LIFECYCLE_NAME, RealRecoveryStore  # noqa: E402
from sell_checker import read_sell_snapshot, review_exit_conditions  # noqa: E402
from sell_exit_plan import confirm_exit_plan  # noqa: E402
from test_pr_regressions import functions_from  # noqa: E402

CHINA = timezone(timedelta(hours=8))


class CatalystReviewAcceptanceTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.lock = FileLock(str(self.root / "fixture.lock"))
        self.symbol = "002352"
        self.pid = "pos.real.sf"
        self.now_dt = datetime(2026, 12, 25, 19, 35, 0, tzinfo=CHINA)
        self.now_ts = self.now_dt.timestamp()
        self._write_real_fixture()

    def _write_real_fixture(self, *, status="active", pid=None, stop=31.99, target=35.80, cat_date="2026-12-18"):
        pid = pid or self.pid
        pos = {
            "symbol": self.symbol, "name": "顺丰夹具", "position_id": pid,
            "status": status, "shares": 200, "cost": 33.00,
            "stop_loss": stop, "target": target, "entry_date": "2026-12-10",
            "risk_version": 1,
        }
        (self.root / "positions.json").write_text(
            json.dumps({"positions": [pos]}, ensure_ascii=False), encoding="utf-8"
        )
        (self.root / "trades.json").write_text(json.dumps([
            {"symbol": self.symbol, "position_id": pid, "event_id": "evt.real.buy1",
             "action": "buy", "shares": 200, "price": 33.0, "date": "2026-12-10"}
        ]), encoding="utf-8")
        (self.root / "account.json").write_text(
            json.dumps({"available_cash": 10000.0, "total_capital": 20000.0}), encoding="utf-8"
        )
        plan_v1 = {
            "domain": "real", "symbol": self.symbol, "position_id": pid,
            "state": "confirmed", "version": 1,
            "confirmed_at": "2026-12-11T09:20:00+08:00",
            "effective_at": "2026-12-11T09:20:00+08:00",
            "thesis": "月度经营简报跟踪", "invalidation": "件量大幅下滑",
            "hard_stop": stop, "confirmation": "intraday",
            "target": target, "target_action": "review",
            "catalyst_review_date": cat_date,
        }
        (self.root / "real_exit_plans.jsonl").write_text(
            json.dumps(plan_v1, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def _seed_daily_followup(self, event_id="daily.real.01", pid=None, day="2026-12-25"):
        pid = pid or self.pid
        event = {
            "event_id": event_id, "event_type": "DAILY_POSITION_REVIEW",
            "domain": "real", "position_id": pid, "symbol": self.symbol,
            "trade_date": day, "recorded_at": self.now_dt.isoformat(),
            "followup_intents": ["daily_position_review"],
        }
        (self.root / "real_close_review_work.json").write_text(
            json.dumps([event], ensure_ascii=False), encoding="utf-8"
        )
        intent = {"domain": "real", "event_id": event_id, "position_id": pid,
                  "work_kind": "daily_position_review"}
        claimed = advance(self.root, self.lock, intent, now=self.now_ts - 60, lease_seconds=300)
        advance(
            self.root, self.lock, intent, now=self.now_ts - 30,
            lease_token=claimed["state"]["lease_token"],
            outcome="evidence_ready", evidence={"source": "fixture"},
        )
        return intent

    def test_cat_t01_t02_t03_claim_merge_weekend_catchup_and_idle_zero_write(self):
        # CAT-T01: Due catalyst claimed even with flat price; idle does zero disk writes
        future_root = self.root / "future_only"
        future_root.mkdir()
        (future_root / "positions.json").write_text(json.dumps({"positions": [{
            "symbol": "600000", "name": "浦发夹具", "position_id": "pos.f1",
            "status": "active", "shares": 100, "entry_date": "2026-12-01",
        }]}), encoding="utf-8")
        (future_root / "real_exit_plans.jsonl").write_text(json.dumps({
            "domain": "real", "symbol": "600000", "position_id": "pos.f1",
            "state": "confirmed", "version": 1, "effective_at": "2026-12-01T09:30:00+08:00",
            "hard_stop": 9.0, "confirmation": "close", "catalyst_review_date": "2026-12-30",
        }) + "\n", encoding="utf-8")
        idle = claim_due_wakeup(future_root, self.lock, now=self.now_dt, check_time="19:30")
        self.assertEqual(idle["status"], "idle")
        self.assertFalse((future_root / WAKEUP_STATE_FILE).exists())

        # Weekend natural-day 19:30 trigger (Saturday 2026-12-26)
        sat_evening = datetime(2026, 12, 26, 19, 31, 0, tzinfo=CHINA)
        claimed = claim_due_wakeup(self.root, self.lock, now=sat_evening, check_time="19:30")
        self.assertEqual(claimed["status"], "claimed")
        self.assertEqual(claimed["count"], 1)
        self.assertEqual(claimed["items"][0]["due_date"], "2026-12-18")

        # CAT-T02: Concurrent duplicate claim blocked while in_flight
        dup = claim_due_wakeup(self.root, self.lock, now=sat_evening + timedelta(seconds=10), check_time="19:30")
        self.assertEqual(dup["status"], "busy")
        self.assertEqual(dup["reason"], "wakeup_dispatch_in_flight")

        # Ack delivered -> same day no repeat
        ack = ack_due_wakeup(self.root, self.lock, dispatch_id=claimed["dispatch_id"],
                             outcome="delivered", now=sat_evening + timedelta(seconds=20))
        self.assertEqual(ack["status"], "ok")
        again = claim_due_wakeup(self.root, self.lock, now=sat_evening + timedelta(minutes=30), check_time="19:30")
        self.assertEqual(again["status"], "idle")

        # CAT-T03: Next morning before 19:30 catches up only overdue < today not dispatched yesterday
        mon_morning = datetime(2026, 12, 28, 9, 0, 0, tzinfo=CHINA)
        catchup = claim_due_wakeup(self.root, self.lock, now=mon_morning, check_time="19:30")
        self.assertEqual(catchup["status"], "claimed")
        self.assertEqual(catchup["count"], 1)

    def test_cat_t04_t05_defer_reject_snippet_and_official_resolve(self):
        cid = "legacy_plan_date:2026-12-18"
        # Search snippet alone cannot resolve
        bad = catalyst_review_command(
            self.root, self.lock, symbol=self.symbol, now=self.now_dt,
            params={
                "action": "resolve", "position_id": self.pid, "catalyst_id": cid,
                "outcome": "verified", "verdict": "in_line",
                "disclosure_title": "某财经摘要", "disclosure_date": "2026-12-20",
                "disclosure_source": "search_engine", "source_kind": "search_snippet_only",
                "summary": "仅摘要未核原文",
            },
        )
        self.assertEqual(bad["status"], "rejected")
        self.assertEqual(bad["reason"], "official_disclosure_required")

        # CAT-T04: Defer keeps open, retains original due_date, requires title+hypothesis for legacy
        defer_res = catalyst_review_command(
            self.root, self.lock, symbol=self.symbol, now=self.now_dt,
            params={
                "action": "defer", "position_id": self.pid, "catalyst_id": cid,
                "title": "12月经营简报", "hypothesis": "件量增速维持10%+",
                "pending_reason": "尚未披露正式公告",
                "next_check_date": "2026-12-28",
                "note": "巨潮截至12/25晚未见原文，顺延复核",
                "request_id": "cat.defer.sf.1",
            },
        )
        self.assertEqual(defer_res["status"], "recorded")
        self.assertEqual(defer_res["item"]["state"], "open")
        self.assertEqual(defer_res["item"]["due_date"], "2026-12-18")
        self.assertEqual(defer_res["item"]["next_check_date"], "2026-12-28")
        self.assertFalse(defer_res["item"]["is_due"])

        # Idempotent replay
        replay = catalyst_review_command(
            self.root, self.lock, symbol=self.symbol, now=self.now_dt,
            params={
                "action": "defer", "position_id": self.pid, "catalyst_id": cid,
                "title": "12月经营简报", "hypothesis": "件量增速维持10%+",
                "pending_reason": "尚未披露正式公告",
                "next_check_date": "2026-12-28",
                "note": "巨潮截至12/25晚未见原文，顺延复核",
                "request_id": "cat.defer.sf.1",
            },
        )
        self.assertTrue(replay["replayed"])

        # CAT-T05: Official disclosure resolves to verified -> no longer due
        resolved = catalyst_review_command(
            self.root, self.lock, symbol=self.symbol, now=self.now_dt,
            params={
                "action": "resolve", "position_id": self.pid, "catalyst_id": cid,
                "outcome": "verified", "verdict": "in_line",
                "disclosure_title": "2026年11月快递物流业务经营简报",
                "disclosure_date": "2026-12-26",
                "disclosure_source": "cninfo_official",
                "summary": "营收与件量增速符合原假设",
                "expected_revision": 1,
                "request_id": "cat.res.sf.1",
            },
        )
        self.assertEqual(resolved["status"], "recorded")
        self.assertEqual(resolved["item"]["state"], "verified")

        summary = summarize_position_catalysts(
            self.root, domain="real", position_id=self.pid,
            plan_catalyst_date="2026-12-18", as_of_date="2026-12-29",
        )
        self.assertFalse(summary["catalyst_due"])
        self.assertIsNone(summary["catalyst_review_date"])
        self.assertEqual(summary["catalyst_open_count"], 0)
        self.assertEqual(summary["verified_count"], 1)

        # Wakeup skips resolved item (0 tokens)
        idle_after = claim_due_wakeup(self.root, self.lock, now=self.now_dt + timedelta(days=4))
        self.assertEqual(idle_after["status"], "idle")

        # sell_checker union-read reflects verified
        snap = read_sell_snapshot(self.root, self.lock, domain="real", symbol=self.symbol, as_of=self.now_dt)
        rev = review_exit_conditions(
            snap["exit_plan"]["plan"], None, None,
            as_of=self.now_dt, max_quote_age_seconds=120,
            executions=snap["executions"], catalyst_items=snap["catalyst_reviews"],
        )
        self.assertEqual(rev["catalyst_date"]["status"], "verified")

    def test_cat_t06_multi_catalyst_non_masking_and_plan_transition(self):
        # Register overdue legacy item + future shareholder meeting (Qingdao Port case)
        r1 = catalyst_review_command(
            self.root, self.lock, symbol=self.symbol, now=self.now_dt,
            params={
                "action": "upsert", "position_id": self.pid,
                "catalyst_id": "legacy_plan_date:2026-12-18",
                "title": "历史经营简报", "hypothesis": "待补核原文",
                "due_date": "2026-12-18", "allow_historical_backfill": True,
                "backfill_basis": "exit_plan v1",
            },
        )
        self.assertEqual(r1["status"], "recorded")
        r2 = catalyst_review_command(
            self.root, self.lock, symbol=self.symbol, now=self.now_dt,
            params={
                "action": "upsert", "position_id": self.pid,
                "title": "股东会审议收购议案", "hypothesis": "顺利通过",
                "due_date": "2026-12-29",
            },
        )
        self.assertEqual(r2["status"], "recorded")

        # Updating exit plan date to 2026-12-29 allowed because BOTH are tracked open
        plan_upd = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params={
                "position_id": self.pid, "expected_version": 1,
                "thesis": "双催化并存", "invalidation": "破位",
                "hard_stop": 32.34, "confirmation": "intraday",
                "catalyst_review_date": "2026-12-29",
                "target": 35.80, "target_action": "review",
            },
            now=lambda: self.now_dt, autonomous=True, reason_code="trail_profit_lock",
        )
        self.assertEqual(plan_upd["status"], "confirmed", plan_upd)

        # Union-read summary MUST still surface the earliest open due date (2026-12-18)!
        summary = summarize_position_catalysts(
            self.root, domain="real", position_id=self.pid,
            plan_catalyst_date="2026-12-29", as_of_date="2026-12-25",
        )
        self.assertTrue(summary["catalyst_due"])
        self.assertEqual(summary["catalyst_review_date"], "2026-12-18")
        self.assertEqual(summary["catalyst_open_count"], 2)

    def test_cat_t07_t08_sf_inheritance_ratchet_and_illegal_rejections(self):
        # CAT-T07: Inherit overdue 2026-12-18 and tighten hard_stop 31.99 -> 32.34 via full followup flow
        intent = self._seed_daily_followup()
        mat = read_for_review(self.root, self.lock, intent, now=self.now_ts)
        good_proposal = {
            "position_id": self.pid, "expected_version": 1,
            "thesis": "顺丰趋势跟踪", "invalidation": "跌破保护线",
            "hard_stop": 32.34, "confirmation": "intraday",
            "target": 35.80, "target_action": "review",
            "catalyst_review_date": "2026-12-18",
        }
        # First test CAT-T08: submit_review rejects silent clear & new past date WITHOUT locking completed
        clear_attempt = submit_review(
            self.root, self.lock, intent, now=self.now_ts,
            basis_digest=mat["basis_digest"],
            decision={
                "verdict": "propose_revision", "rationale": "try silent clear",
                "proposal": {k: v for k, v in good_proposal.items() if k != "catalyst_review_date"},
            },
        )
        self.assertEqual(clear_attempt["status"], "rejected")
        self.assertEqual(clear_attempt["reason"], "catalyst_silent_clear_forbidden")

        other_past = submit_review(
            self.root, self.lock, intent, now=self.now_ts,
            basis_digest=mat["basis_digest"],
            decision={
                "verdict": "propose_revision", "rationale": "try change past date",
                "proposal": dict(good_proposal, catalyst_review_date="2026-12-19"),
            },
        )
        self.assertEqual(other_past["status"], "rejected")
        self.assertEqual(other_past["reason"], "catalyst_review_date_in_past")

        overwrite = submit_review(
            self.root, self.lock, intent, now=self.now_ts,
            basis_digest=mat["basis_digest"],
            decision={
                "verdict": "propose_revision", "rationale": "try overwrite untracked",
                "proposal": dict(good_proposal, catalyst_review_date="2026-12-29"),
            },
        )
        self.assertEqual(overwrite["status"], "rejected")
        self.assertEqual(overwrite["reason"], "unresolved_catalyst_date_overwrite_forbidden")

        # Still evidence_ready (not deadlocked!), so valid inherited revision succeeds
        ok_sub = submit_review(
            self.root, self.lock, intent, now=self.now_ts,
            basis_digest=mat["basis_digest"],
            decision={"verdict": "propose_revision", "rationale": "raise stop keep cat open", "proposal": good_proposal},
        )
        self.assertEqual(ok_sub["status"], "recorded")
        rb = read_for_review(self.root, self.lock, intent, now=self.now_ts + 1)
        pub = confirm_review_proposal(
            self.root, self.lock, intent, now=self.now_ts + 2,
            review_digest=rb["review_digest"], autonomous=True,
        )
        self.assertEqual(pub["status"], "confirmed", pub)
        self.assertEqual(pub["plan"]["hard_stop"], 32.34)
        self.assertEqual(pub["inherited_overdue_catalyst_date"], "2026-12-18")

        # Lowering stop or relaxing confirmation still rejected with status='rejected'
        low = confirm_exit_plan(
            self.root, self.lock, domain="real", symbol=self.symbol,
            params=dict(good_proposal, expected_version=2, hard_stop=31.0),
            now=lambda: self.now_dt + timedelta(minutes=1),
            autonomous=True, reason_code="trail_profit_lock",
        )
        self.assertEqual(low["status"], "rejected")
        self.assertEqual(low["reason"], "autonomous_hard_stop_lowering_forbidden")

    def test_cat_t09_daily_pack_keeps_catalyst_review_due_when_followup_completed(self):
        intent = self._seed_daily_followup()
        mat = read_for_review(self.root, self.lock, intent, now=self.now_ts)
        submit_review(
            self.root, self.lock, intent, now=self.now_ts,
            basis_digest=mat["basis_digest"],
            decision={"verdict": "maintain", "rationale": "price normal"},
        )
        pack = build_daily_pack(self.root, {"date": "2026-12-25", "offline": True})
        card = pack["holdings"]["real"]["items"][0]
        self.assertEqual(card["latest_review"]["status"], "completed")
        self.assertIn("catalyst_review_due", card["review_triggers"])
        self.assertTrue(card["needs_deep_review"])
        self.assertTrue(card["catalyst_review"]["catalyst_due"])

    def test_cat_t10_reopen_isolation_and_recovery_domain_separation(self):
        # Verify isolation from RealRecoveryStore._LEDGER_NAMES
        self.assertNotIn(LEDGER_FILE, _LEDGER_NAMES)
        self.assertNotIn(WAKEUP_STATE_FILE, _LEDGER_NAMES)

        up = catalyst_review_command(
            self.root, self.lock, symbol=self.symbol, now=self.now_dt,
            params={
                "action": "upsert", "position_id": self.pid,
                "title": "旧仓催化", "hypothesis": "观察",
                "due_date": "2026-12-28",
            },
        )
        cid = up["item"]["catalyst_id"]
        # Reopen symbol with new position_id
        self._write_real_fixture(status="active", pid="pos.real.sf.reopened", cat_date="2027-01-10")
        # Attempting to resolve old position_id catalyst with new position_id fails
        cross = catalyst_review_command(
            self.root, self.lock, symbol=self.symbol, now=self.now_dt,
            params={
                "action": "resolve", "position_id": "pos.real.sf.reopened",
                "catalyst_id": cid, "outcome": "verified", "verdict": "in_line",
                "disclosure_title": "公告", "disclosure_date": "2026-12-28",
                "disclosure_source": "cninfo", "summary": "wrong cycle",
            },
        )
        self.assertEqual(cross["status"], "rejected")
        self.assertEqual(cross["reason"], "catalyst_not_found")

        # RealRecoveryStore journal presence does NOT corrupt catalyst ledger check
        self.assertTrue(fold_catalyst_reviews(self.root)["status"] == "ok")

    def test_cat_t11_hard_stop_alert_independent_of_catalyst_due(self):
        cooldown_path = self.root / "alert_cooldowns.json"
        spot_df = pd.DataFrame([{
            "代码": self.symbol, "名称": "顺丰夹具", "最新价": 31.80,
            "涨跌幅": -3.5, "最高": 32.90, "昨收": 32.95,
            "量比": 1.8, "换手率": 1.2, "流通市值": 1e11,
            "时间戳": "20261225100000", "source": "tencent",
        }])
        now_scan = datetime(2026, 12, 25, 10, 0, 30, tzinfo=CHINA)
        ns = {
            "PLUGIN_DIR": str(self.root),
            "DATA_LOCK": self.lock,
            "os": type("OS", (), {"environ": {"GUANLAN_EXIT_PLAN_MONITOR_ENABLED": "1"}})(),
            "datetime": datetime,
            "pd": pd,
            "read_watchlist": lambda: [],
            "read_positions": lambda: json.loads((self.root / "positions.json").read_text(encoding="utf-8"))["positions"],
            "_get_spot_data": Mock(return_value=spot_df),
            "get_hs300_change": lambda: 0,
            "_tencent_batch_quotes": Mock(side_effect=AssertionError("unexpected fallback")),
            "get_kline_with_indicators": lambda *a, **k: {},
            "_get_daily_basic": lambda *a: {},
            "get_capital_flow": lambda *a: {},
            "_max_severity": lambda a, b: max((a, b), key={"normal": 0, "medium": 1, "high": 2, "critical": 3}.__getitem__),
            "log": lambda *a: None,
        }
        functions_from(BASE / "gl_monitoring.py", ["scan_anomalies_enhanced"], ns)
        with patch("alert_cooldowns.ALERT_COOLDOWNS_PATH", cooldown_path), \
             patch("alert_cooldowns.alert_now", return_value=now_scan), \
             patch("gl_index_basis._clock", return_value=now_scan), \
             patch("paper_monitor.active_snapshot", return_value=([], {})):
            res = ns["scan_anomalies_enhanced"]()

        alerts = [a for a in res["anomalies"] if a.get("position") and a["code"] == self.symbol]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["severity"], "critical")
        kinds = {e["kind"] for e in alerts[0]["delivery_events"]}
        self.assertIn("触及计划止损线（待核价）", kinds)
        self.assertFalse(any("催化" in k for k in kinds))
        self.assertTrue(res["position_monitoring"][0]["catalyst_due"])


if __name__ == "__main__":
    unittest.main()
