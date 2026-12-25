# -*- coding: utf-8 -*-
"""Isolated acceptance tests for GL-PULSE-04/05, deterministic hard-stop push, and GL-PATROL-V4 cutover."""
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from filelock import FileLock

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import alert_cooldowns as ac  # noqa: E402
from booking_followup_store import _LEDGER_NAMES  # noqa: E402
from gl_paper_todo import TODO_FILE, paper_todo_command  # noqa: E402
from gl_pulse_watch import ack_hard_stop_push, load_watch_snapshot, reserve_hard_stop_push  # noqa: E402
try:
    from maintenance import patrol_v4_cutover as cutover  # noqa: E402
except ModuleNotFoundError:
    cutover = None
from pulse_worker import handle as pulse_worker_handle  # noqa: E402

CHINA = timezone(timedelta(hours=8))


class PaperTodoAndPulseWatchTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.lock = FileLock(str(self.root / "fixture.lock"))
        self.now_dt = datetime(2026, 12, 25, 10, 5, 0, tzinfo=CHINA)

        self._write_json("positions.json", {
            "positions": [
                {
                    "symbol": "600001", "name": "夹具实盘A", "position_id": "pos.real.a",
                    "status": "active", "shares": 200, "cost": 10.0,
                    "stop_loss": 9.5, "target": 12.0, "entry_date": "2026-12-10",
                },
                {
                    "symbol": "000002", "name": "夹具实盘B", "position_id": "pos.real.b",
                    "status": "active", "shares": 100, "cost": 20.0,
                    "stop_loss": 19.0, "target": 24.0, "entry_date": "2026-12-12",
                },
            ]
        })
        self._write_json("trades.json", [])
        self._write_jsonl("real_exit_plans.jsonl", [
            {
                "domain": "real", "position_id": "pos.real.a", "symbol": "600001",
                "state": "confirmed", "version": 1, "hard_stop": 9.6, "target": 12.0,
                "structure_price": 9.9, "confirmation": "intraday",
                "target_action": "review",
                "confirmed_at": "2026-12-20T21:15:00+08:00",
                "effective_at": "2026-12-20T21:15:00+08:00",
                "thesis": "趋势支撑", "invalidation": "破位退出",
            },
            {
                "domain": "real", "position_id": "pos.real.b", "symbol": "000002",
                "state": "confirmed", "version": 1, "hard_stop": 19.2, "target": 24.0,
                "confirmation": "close",
                "target_action": "review",
                "confirmed_at": "2026-12-20T21:15:00+08:00",
                "effective_at": "2026-12-20T21:15:00+08:00",
                "thesis": "收盘确认", "invalidation": "收盘破位",
            },
        ])
        self._write_jsonl("judgments.jsonl", [])
        self._write_json("paper_positions.json", {
            "positions": [
                {
                    "symbol": "600888", "name": "夹具模拟A", "position_id": "pos.paper.a",
                    "group": "exp", "status": "active", "shares": 200, "cost": 15.0,
                    "stop_loss": 14.0, "target": 17.5, "entry_date": "2026-12-20",
                },
                {
                    "symbol": "603868", "name": "夹具倒挂B", "position_id": "pos.paper.inv",
                    "group": "exp", "status": "active", "shares": 100, "cost": 37.0,
                    "stop_loss": 36.5, "target": 35.15, "entry_date": "2026-12-20",
                },
            ]
        })

    def _write_json(self, name, payload):
        (self.root / name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _write_jsonl(self, name, rows):
        text = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
        (self.root / name).write_text(text + ("\n" if text else ""), encoding="utf-8")

    def test_paper_todo_lifecycle_replay_and_isolation(self):
        self.assertNotIn(TODO_FILE, _LEDGER_NAMES)
        paper_before = (self.root / "paper_positions.json").read_bytes()

        # sync_day writes structured next-day sell + exp watch todos
        sync_res = paper_todo_command(
            self.root, self.lock,
            params={
                "action": "sync_day",
                "valid_on": "2026-12-25",
                "request_id": "ptodo_sync_20261224",
                "items": [
                    {
                        "kind": "partial_profit",
                        "symbol": "600888",
                        "name": "夹具模拟A",
                        "group": "exp",
                        "position_id": "pos.paper.a",
                        "intent": "target_hit",
                        "trigger_price": 17.2,
                        "trigger_direction": "at_or_above",
                        "planned_shares": 100,
                        "conditions": "首触目标减半",
                        "suggested_request_id": "psell_600888_20261225",
                    },
                    {
                        "kind": "exp_entry_watch",
                        "symbol": "600999",
                        "name": "夹具候选C",
                        "group": "exp",
                        "intent": "left_rebound",
                        "entry_low": 20.0,
                        "entry_high": 20.4,
                        "stop_loss": 19.0,
                        "target": 23.0,
                        "entry_mode": "mean_reversion",
                        "conditions": "企稳回踩区间",
                    },
                ],
            },
            now=self.now_dt,
        )
        self.assertEqual(sync_res["status"], "recorded")
        self.assertEqual(sync_res["count"], 2)
        sell_todo_id = next(x["todo_id"] for x in sync_res["items"] if x["kind"] == "partial_profit")

        # Idempotent replay returns same payload; different payload returns conflict
        replay = paper_todo_command(
            self.root, self.lock,
            params={
                "action": "sync_day",
                "valid_on": "2026-12-25",
                "request_id": "ptodo_sync_20261224",
                "items": [
                    {
                        "kind": "partial_profit",
                        "symbol": "600888",
                        "name": "夹具模拟A",
                        "group": "exp",
                        "position_id": "pos.paper.a",
                        "intent": "target_hit",
                        "trigger_price": 17.2,
                        "trigger_direction": "at_or_above",
                        "planned_shares": 100,
                        "conditions": "首触目标减半",
                        "suggested_request_id": "psell_600888_20261225",
                    },
                    {
                        "kind": "exp_entry_watch",
                        "symbol": "600999",
                        "name": "夹具候选C",
                        "group": "exp",
                        "intent": "left_rebound",
                        "entry_low": 20.0,
                        "entry_high": 20.4,
                        "stop_loss": 19.0,
                        "target": 23.0,
                        "entry_mode": "mean_reversion",
                        "conditions": "企稳回踩区间",
                    },
                ],
            },
            now=self.now_dt,
        )
        self.assertTrue(replay["replayed"])
        conflict = paper_todo_command(
            self.root, self.lock,
            params={"action": "sync_day", "valid_on": "2026-12-25", "request_id": "ptodo_sync_20261224", "items": []},
            now=self.now_dt,
        )
        self.assertEqual(conflict["status"], "conflict")

        # upsert an overdue deferred stop from prior day
        up_old = paper_todo_command(
            self.root, self.lock,
            params={
                "action": "upsert",
                "valid_on": "2026-12-24",
                "kind": "deferred_stop",
                "symbol": "600888",
                "position_id": "pos.paper.a",
                "intent": "stop_loss_hit",
                "trigger_price": 14.0,
                "trigger_direction": "at_or_below",
                "conditions": "跨日顺延止损",
            },
            now=self.now_dt,
        )
        self.assertEqual(up_old["status"], "recorded")

        # mark done requires execution_ref
        bad_mark = paper_todo_command(
            self.root, self.lock,
            params={"action": "mark", "todo_id": sell_todo_id, "state": "done"},
            now=self.now_dt,
        )
        self.assertEqual(bad_mark["status"], "rejected")
        self.assertEqual(bad_mark["reason"], "execution_ref_required")

        good_mark = paper_todo_command(
            self.root, self.lock,
            params={"action": "mark", "todo_id": sell_todo_id, "state": "done", "execution_ref": "evt.paper.abc123"},
            now=self.now_dt,
        )
        self.assertEqual(good_mark["status"], "recorded")

        # Re-syncing day preserves terminal done item and does not re-open it
        resync = paper_todo_command(
            self.root, self.lock,
            params={
                "action": "sync_day",
                "valid_on": "2026-12-25",
                "items": [{
                    "kind": "partial_profit",
                    "symbol": "600888",
                    "position_id": "pos.paper.a",
                    "intent": "target_hit",
                    "trigger_price": 17.2,
                    "trigger_direction": "at_or_above",
                    "conditions": "首触目标减半",
                }],
            },
            now=self.now_dt,
        )
        self.assertEqual(resync["status"], "recorded")
        self.assertEqual(resync["count"], 0)

        # Next day (2026-12-26): overdue deferred_stop stays pending, old exp_entry_watch is dropped
        listed_next = paper_todo_command(
            self.root, self.lock,
            params={"action": "list", "valid_on": "2026-12-26", "state": "pending"},
            now=self.now_dt + timedelta(days=1),
        )
        self.assertEqual(listed_next["status"], "ok")
        self.assertEqual([x["kind"] for x in listed_next["items"]], ["deferred_stop"])

        # Never touched paper_positions.json
        self.assertEqual((self.root / "paper_positions.json").read_bytes(), paper_before)

    def test_watch_snapshot_and_inverted_target_isolation(self):
        paper_todo_command(
            self.root, self.lock,
            params={
                "action": "upsert",
                "valid_on": "2026-12-25",
                "kind": "exp_entry_watch",
                "symbol": "600999",
                "intent": "left_rebound",
                "entry_low": 20.0,
                "entry_high": 20.5,
                "stop_loss": 19.0,
                "target": 23.0,
                "conditions": "观察区间",
            },
            now=self.now_dt,
        )
        snap = pulse_worker_handle(
            {"op": "load_targets", "plan_monitor_enabled": True},
            root=self.root, lock=self.lock, now=self.now_dt.timestamp(),
        )
        self.assertEqual(snap["status"], "ok")
        real_a = next(r for r in snap["real_positions"] if r["symbol"] == "600001")
        self.assertEqual(real_a["stop_loss"], 9.6)
        self.assertEqual(real_a["structure_price"], 9.9)
        self.assertEqual(real_a["confirmation"], "intraday")
        real_b = next(r for r in snap["real_positions"] if r["symbol"] == "000002")
        self.assertEqual(real_b["confirmation"], "close")
        inv = next(r for r in snap["paper_positions"] if r["symbol"] == "603868")
        self.assertTrue(inv["target_isolated"])
        self.assertIn("600999", snap["symbols"])
        self.assertEqual(len(snap["paper_todos"]), 1)

    def test_hard_stop_reserve_ack_shares_cooldown_with_r7(self):
        cd_file = str(self.root / "alert_cooldowns.json")
        with patch.object(ac, "ALERT_COOLDOWNS_PATH", cd_file):
            # close-confirmed plan skips intraday hard-stop push
            skipped = reserve_hard_stop_push(
                self.root, self.lock,
                symbol="000002", price=19.0, quote_timestamp="2026-12-25 10:05:00",
                now=self.now_dt, plan_monitor_enabled=True,
            )
            self.assertEqual(skipped["status"], "skipped")
            self.assertEqual(skipped["reason"], "close_confirmation_not_intraday_hard_stop")

            # intraday hard stop reserves both channels and uses WeCom-friendly message text
            res = reserve_hard_stop_push(
                self.root, self.lock,
                symbol="600001", price=9.55, quote_timestamp="2026-12-25 10:05:00",
                now=self.now_dt, plan_monitor_enabled=True,
            )
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["reservations"]["email"]["status"], "reserved")
            self.assertEqual(res["reservations"]["wecom"]["status"], "reserved")
            self.assertIn("wecom_message", res["messages"])

            for ch in ("email", "wecom"):
                ack = ack_hard_stop_push(
                    self.root, self.lock,
                    channel=ch, attempt_id=res["reservations"][ch]["attempt_id"],
                    outcome="delivered", symbol="600001", now=self.now_dt,
                )
                self.assertEqual(ack["status"], "recorded")

            # Same price 2 minutes later is blocked by shared cooldown (R7 shares exact ledger)
            dup = reserve_hard_stop_push(
                self.root, self.lock,
                symbol="600001", price=9.55, quote_timestamp="2026-12-25 10:07:00",
                now=self.now_dt + timedelta(minutes=2), plan_monitor_enabled=True,
            )
            self.assertEqual(dup["status"], "ok")
            self.assertEqual(dup["reservations"]["email"]["status"], "not_reserved")
            self.assertEqual(dup["reservations"]["wecom"]["status"], "not_reserved")
            self.assertEqual(dup["reservations"]["email"]["decisions"][res["event_id"]], "cooldown")
            self.assertEqual(dup["reservations"]["wecom"]["decisions"][res["event_id"]], "cooldown")

            # >1% adverse deterioration breaks cooldown and escalates
            esc = reserve_hard_stop_push(
                self.root, self.lock,
                symbol="600001", price=9.40, quote_timestamp="2026-12-25 10:09:00",
                now=self.now_dt + timedelta(minutes=4), plan_monitor_enabled=True,
            )
            self.assertEqual(esc["status"], "ok")
            self.assertEqual(esc["reservations"]["email"]["status"], "reserved")
            self.assertEqual(esc["reservations"]["wecom"]["status"], "reserved")

    @unittest.skipUnless(cutover is not None, "maintenance/patrol_v4_cutover.py not present in standalone release package")
    def test_patrol_v4_cutover_modes_and_no_secret_leak(self):
        fake_user = "SyntheticTestUser99"
        task_file = self.root / "task-center-data.json"
        backup_dir = self.root / "backups"
        sample_tasks = {
            "version": 1,
            "globalEnabled": True,
            "settings": {},
            "tasks": [
                {
                    "id": cutover.R7_MAIN_ID,
                    "name": "观澜·盘中异动扫描",
                    "type": "custom_prompt",
                    "enabled": True,
                    "schedule": {"mode": "cron", "cronValue": "*/20 9-11,13-14 * * 1-5"},
                    "targets": {"agents": ["观澜"]},
                    "dispatch": {"channel": "AgentAssistant", "temporaryContact": True},
                    "payload": {
                        "promptTemplate": f"4. 企微WeComBridge，command=PushMessage，agent=观澜，userId={fake_user}。\n2. LightMemo检索上一实际交易日日报的「次日模拟盘待办」",
                        "availablePlaceholders": [],
                    },
                    "runtime": {},
                    "meta": {},
                },
                {
                    "id": cutover.R7_CLOSE_ID,
                    "name": "观澜·尾盘补扫",
                    "type": "custom_prompt",
                    "enabled": True,
                    "schedule": {"mode": "cron", "cronValue": "52 14 * * 1-5"},
                    "targets": {"agents": ["观澜"]},
                    "dispatch": {"channel": "AgentAssistant", "temporaryContact": True},
                    "payload": {"promptTemplate": "简短测试提示词", "availablePlaceholders": []},
                    "runtime": {},
                    "meta": {},
                },
                {
                    "id": cutover.R63_ID,
                    "name": "观澜·盘后日报",
                    "type": "custom_prompt",
                    "enabled": True,
                    "schedule": {"mode": "cron", "cronValue": "5 21 * * 1-5"},
                    "targets": {"agents": ["观澜"]},
                    "dispatch": {"channel": "AgentAssistant", "temporaryContact": True},
                    "payload": {
                        "promptTemplate": f"顺延不写成已成交。\n3. 企微WeComBridge，command=PushMessage，agent=观澜，userId={fake_user}。",
                        "availablePlaceholders": [],
                    },
                    "runtime": {},
                    "meta": {},
                },
            ],
            "history": [],
        }
        task_file.write_text(json.dumps(sample_tasks, ensure_ascii=False, indent=2), encoding="utf-8")

        def run_cli(flag):
            proc = subprocess.run(
                [sys.executable, str(BASE / "maintenance" / "patrol_v4_cutover.py"),
                 "--task-file", str(task_file), "--backup-dir", str(backup_dir), flag],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            self.assertNotIn(fake_user, proc.stdout)
            self.assertNotIn(fake_user, proc.stderr)
            return json.loads(proc.stdout)

        prep = run_cli("--prepare-transition")
        self.assertEqual(prep["transition_state"], "transition_prepared")
        self.assertTrue(prep["r7_enabled"][cutover.R7_MAIN_ID])
        self.assertEqual(prep["v4_tasks_present"], 4)
        self.assertTrue(all(v is False for v in prep["v4_enabled"].values()))
        self.assertTrue(prep["r63_patched"])
        self.assertTrue(all(prep["r7_patched"].values()))
        self.assertTrue(list(backup_dir.glob("task-center-data.pre_prepare_transition_*.json")))

        # Verify userId was silently carried into V4 prompt body
        data_after = json.loads(task_file.read_text(encoding="utf-8"))
        v4_0935 = next(t for t in data_after["tasks"] if t["id"] == "gl_patrol_v4_0935")
        self.assertIn(fake_user, v4_0935["payload"]["promptTemplate"])

        act = run_cli("--activate-v4")
        self.assertEqual(act["transition_state"], "v4_active")
        self.assertFalse(act["r7_enabled"][cutover.R7_MAIN_ID])
        self.assertTrue(all(v is True for v in act["v4_enabled"].values()))

        rb = run_cli("--rollback-r7")
        self.assertEqual(rb["transition_state"], "transition_prepared")
        self.assertTrue(rb["r7_enabled"][cutover.R7_MAIN_ID])
        self.assertTrue(rb["r7_enabled"][cutover.R7_CLOSE_ID])
        self.assertTrue(all(v is False for v in rb["v4_enabled"].values()))


if __name__ == "__main__":
    unittest.main()
