# -*- coding: utf-8 -*-
"""GL-GROWTH & GL-STUDIO Python unit & adversarial tests (isolated temp dirs, zero network)."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from filelock import FileLock

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_daily_pack
import gl_growth_archive as ga
import gl_pulse_watch as pw
import pulse_worker


class TestGlGrowthArchiveAndStudio(unittest.TestCase):
    def test_growth_t01_cold_start_zero_writes_and_blind_redaction(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "g.lock"))
            # Cold start overview returns 4 built-in seed lessons without writing growth_archive.jsonl
            ov = ga.growth_archive_command(root, lock, params={"action": "overview"})
            self.assertEqual(ov["status"], "ok")
            self.assertEqual(len(ov["lessons"]), 4)
            self.assertFalse((root / "growth_archive.jsonl").exists())

            # Daily pack cold start also stays strictly zero-write and compact
            pack = gl_daily_pack.build_daily_pack(root, {"date": "2026-12-25", "offline": True}, host=None)
            self.assertEqual(pack["status"], "ok")
            self.assertTrue(len(pack.get("active_lessons") or []) >= 1)
            self.assertLess(pack["meta"]["payload_bytes_approx"], 16384)
            self.assertEqual([p.name for p in root.iterdir()], [])

            # Unrevealed blind eval sample must redact symbol, name, q_baseline, internal_identity, ts_code, code
            (root / "blind_eval_ledger.jsonl").write_text(
                json.dumps({
                    "sample_id": "be-secret",
                    "status": "sealed",
                    "symbol": "600519",
                    "name": "贵州茅台",
                    "ts_code": "600519.SH",
                    "code": "600519",
                    "q_baseline": {"decision": "buy"},
                    "internal_identity": {"src": "trend"},
                    "blind_packet": {"symbol": "600519", "name": "贵州茅台", "rsi6": 45},
                    "seal": {"symbol": "600519", "q_baseline": {"x": 1}, "as_of_date": "2026-12-25"},
                }) + "\n",
                encoding="utf-8",
            )
            ov2 = ga.growth_archive_command(root, lock, params={"action": "overview"})
            b = ov2["cabinets"]["blind_eval_samples"][0]
            self.assertIsNone(b["symbol"])
            self.assertEqual(b["name"], "【盲评封存】")
            for k in ("q_baseline", "internal_identity", "ts_code", "code"):
                self.assertNotIn(k, b)
                self.assertNotIn(k, b["blind_packet"])
                self.assertNotIn(k, b["seal"])

    def test_growth_t02_three_voice_evaluation_freezes_raw_ledgers(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "g.lock"))
            j_path = root / "judgments.jsonl"
            t_path = root / "trades.json"
            j_path.write_text(json.dumps({
                "judgment_id": "jdg.1",
                "timestamp": "2026-12-20T10:00:00+08:00",
                "symbol": "601298",
                "domain": "real",
                "record_kind": "directional_forecast",
                "direction": "up",
                "probability": 0.7,
                "thesis": "港口稳健",
            }) + "\n", encoding="utf-8")
            (root / "results.jsonl").write_text(json.dumps({
                "judgment_id": "jdg.1", "hit": 1,
            }) + "\n", encoding="utf-8")
            t_path.write_text(json.dumps([{"symbol": "601298", "action": "buy", "price": 11.0, "shares": 100, "date": "2026-12-20"}]), encoding="utf-8")
            j_hash = hashlib.sha256(j_path.read_bytes()).hexdigest()
            t_hash = hashlib.sha256(t_path.read_bytes()).hexdigest()

            r_agent = ga.growth_archive_command(root, lock, params={
                "action": "evaluate", "actor": "agent", "target_kind": "judgment",
                "target_id": "jdg.1", "symbol": "601298", "scenario": "hold_vs_exit",
                "process_score": 5, "quadrant": "good_process_good_outcome",
                "note": "自评逻辑和资金共振", "request_id": "ev.a.1",
            })
            self.assertEqual(r_agent["status"], "ok")
            r_partner = ga.growth_archive_command(root, lock, params={
                "action": "evaluate", "actor": "partner", "target_kind": "judgment",
                "target_id": "jdg.1", "symbol": "601298", "scenario": "hold_vs_exit",
                "process_score": 3, "quadrant": "bad_process_good_luck",
                "note": "搭档纠偏：运气成分较大，下次别太乐观", "pinned_warning": True,
                "request_id": "ev.p.1",
            })
            self.assertEqual(r_partner["status"], "ok")

            # Raw frozen ledgers must be byte-identical
            self.assertEqual(hashlib.sha256(j_path.read_bytes()).hexdigest(), j_hash)
            self.assertEqual(hashlib.sha256(t_path.read_bytes()).hexdigest(), t_hash)

            ov = ga.growth_archive_command(root, lock, params={"action": "overview"})
            s4 = ov["growth_scorecard"]["stage4_alignment"]
            self.assertEqual(s4["paired_count"], 1)
            self.assertEqual(s4["self_vs_partner_delta"], 2.0)
            self.assertEqual(s4["quadrant_agreement_pct"], 0.0)

            tl = ga.growth_archive_command(root, lock, symbol="601298", params={"action": "timeline"})
            self.assertEqual(tl["status"], "ok")
            self.assertGreaterEqual(tl["events_count"], 2)

            # Pinned warning recalled for 601298
            recalled = ga.recall_active_lessons(root, symbol="601298", scenario="hold_vs_exit", limit=3)
            self.assertTrue(any(x["kind"] == "pinned_warning" and x.get("symbol") == "601298" for x in recalled))

    def test_growth_t03_lesson_lifecycle_and_retired_exclusion(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "g.lock"))
            # Retiring without evidence_ref must be rejected
            bad_retire = ga.growth_archive_command(root, lock, params={
                "action": "upsert_lesson", "title": "旧经验测试", "stage": "retired",
                "rule_summary": "这是一条没有依据想退役的规则", "evidence_ref": "",
            })
            self.assertEqual(bad_retire["status"], "rejected")
            self.assertEqual(bad_retire["reason"], "retire_requires_evidence_ref")

            # Trial lesson (unpinned) must NOT be recalled
            tr = ga.growth_archive_command(root, lock, params={
                "action": "upsert_lesson", "lesson_id": "lsn.t1", "title": "未验证假设ABC",
                "stage": "trial", "rule_summary": "仅假设尚未验证", "symbols": ["600036"],
                "scenarios": ["entry"], "pinned": False,
            })
            self.assertEqual(tr["status"], "ok")
            rec1 = ga.recall_active_lessons(root, symbol="600036", scenario="entry", limit=3)
            self.assertFalse(any(x["id"] == "lsn.t1" for x in rec1))

            # Anti-superstition gate: bare promotion of trial -> active with 0/1 supports & non-empirical ref MUST be rejected
            blocked = ga.growth_archive_command(root, lock, params={
                "action": "transition_lesson", "lesson_id": "lsn.t1", "stage": "active",
                "evidence_ref": "赢了一次感觉不错",
            })
            self.assertEqual(blocked["status"], "rejected")
            self.assertEqual(blocked["reason"], "insufficient_evidence_for_active_promotion")

            # Record 1st support + duplicate evidence_id (must deduplicate, no double counting)
            e1 = ga.growth_archive_command(root, lock, params={
                "action": "record_evidence", "lesson_id": "lsn.t1", "evidence_id": "tr.1",
                "verdict": "support", "symbol": "600036", "note": "首笔验证",
            })
            self.assertEqual(e1["status"], "ok")
            self.assertFalse(e1["deduplicated"])
            self.assertEqual(e1["lesson"]["support_count"], 1)
            self.assertFalse(e1["lesson"]["promotion_ready"])

            e1_dup = ga.growth_archive_command(root, lock, params={
                "action": "record_evidence", "lesson_id": "lsn.t1", "evidence_id": "tr.1",
                "verdict": "support", "symbol": "600036", "note": "重复上报",
            })
            self.assertEqual(e1_dup["status"], "ok")
            self.assertTrue(e1_dup["deduplicated"])
            self.assertEqual(e1_dup["lesson"]["support_count"], 1)

            # 2nd distinct support on SAME symbol -> still blocked (requires >=3 supports across >=2 contexts!)
            e2 = ga.growth_archive_command(root, lock, params={
                "action": "record_evidence", "lesson_id": "lsn.t1", "evidence_id": "tr.2",
                "verdict": "support", "symbol": "600036", "note": "二次验证",
            })
            self.assertEqual(e2["lesson"]["support_count"], 2)
            self.assertFalse(e2["lesson"]["promotion_ready"])

            blocked2 = ga.growth_archive_command(root, lock, params={
                "action": "transition_lesson", "lesson_id": "lsn.t1", "stage": "active",
                "evidence_ref": "同股两次还不够",
            })
            self.assertEqual(blocked2["status"], "rejected")
            self.assertEqual(blocked2["reason"], "insufficient_evidence_for_active_promotion")

            # 3rd distinct support on ANOTHER symbol -> promotion_ready=True -> promote to active -> MUST be recalled
            e3 = ga.growth_archive_command(root, lock, params={
                "action": "record_evidence", "lesson_id": "lsn.t1", "evidence_id": "tr.3",
                "verdict": "support", "symbol": "601298", "note": "跨股三次验证",
            })
            self.assertEqual(e3["lesson"]["support_count"], 3)
            self.assertEqual(e3["lesson"]["distinct_support_contexts"], 2)
            self.assertTrue(e3["lesson"]["promotion_ready"])

            tx1 = ga.growth_archive_command(root, lock, params={
                "action": "transition_lesson", "lesson_id": "lsn.t1", "stage": "active",
                "evidence_ref": "三笔跨标的实战验证通过",
            })
            self.assertEqual(tx1["status"], "ok")
            rec2 = ga.recall_active_lessons(root, symbol="600036", scenario="entry", limit=3)
            self.assertTrue(any(x["id"] == "lsn.t1" for x in rec2))

            # 2 distinct counter evidences on active rule -> demotion_warning=True
            ga.growth_archive_command(root, lock, params={
                "action": "record_evidence", "lesson_id": "lsn.t1", "evidence_id": "tr.bad1", "verdict": "counter",
            })
            ec2 = ga.growth_archive_command(root, lock, params={
                "action": "record_evidence", "lesson_id": "lsn.t1", "evidence_id": "tr.bad2", "verdict": "counter",
            })
            self.assertTrue(ec2["lesson"]["demotion_warning"])

            # Retire with evidence -> MUST NEVER be recalled
            tx2 = ga.growth_archive_command(root, lock, params={
                "action": "transition_lesson", "lesson_id": "lsn.t1", "stage": "retired",
                "evidence_ref": "三年样本外实证推翻该假设",
            })
            self.assertEqual(tx2["status"], "ok")
            rec3 = ga.recall_active_lessons(root, symbol="600036", scenario="entry", limit=3)
            self.assertFalse(any(x["id"] == "lsn.t1" for x in rec3))
            self.assertFalse(any(x["id"] == "lsn.seed.early_be3_falsified" for x in rec3))

    def test_growth_t04_custom_pulse_rules_and_worker(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "g.lock"))
            (root / "positions.json").write_text(json.dumps({"positions": []}), encoding="utf-8")
            (root / "paper_positions.json").write_text(json.dumps({"positions": []}), encoding="utf-8")
            (root / "pulse_custom_rules.json").write_text(json.dumps({
                "rules": [
                    {"rule_id": "r.once", "symbol": "000963", "rule_type": "price_at_or_below", "threshold": 23.7, "cooldown_mode": "once_archive", "enabled": True},
                    {"rule_id": "r.idx", "symbol": "sh000300", "rule_type": "pct_chg_at_or_below", "threshold": -1.5, "cooldown_mode": "daily_cooldown", "enabled": True},
                    {"rule_id": "r.exp", "symbol": "600000", "rule_type": "price_at_or_above", "threshold": 12.0, "expires_on": "2020-01-01", "enabled": True},
                ],
            }), encoding="utf-8")
            snap = pw.load_watch_snapshot(root, lock, now=1766628000)  # 2025-12-25
            self.assertEqual(snap["status"], "ok")
            self.assertIn("000963", snap["symbols"])
            self.assertIn("sh000300", snap["symbols"])
            self.assertNotIn("600000", snap["symbols"])
            self.assertEqual(len(snap["custom_rules"]), 2)

            m1 = pulse_worker.handle({"op": "mark_custom_rule_triggered", "rule_id": "r.once"}, root=root, lock=lock)
            self.assertEqual(m1["status"], "ok")
            self.assertTrue(m1["archived"])
            m2 = pulse_worker.handle({"op": "mark_custom_rule_triggered", "rule_id": "r.idx"}, root=root, lock=lock)
            self.assertEqual(m2["status"], "ok")
            self.assertFalse(m2["archived"])
            rls = pulse_worker.handle({"op": "recall_lessons", "scenario": "hold_vs_exit", "limit": 2}, root=root, lock=lock)
            self.assertEqual(rls["status"], "ok")
            self.assertTrue(len(rls["active_lessons"]) >= 1)

    def test_growth_adv_security_traversal_and_replay(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "VCPToolBox" / "Plugin" / "GuanLan"
            dn = Path(td) / "VCPToolBox" / "DailyNote" / "观澜"
            root.mkdir(parents=True)
            dn.mkdir(parents=True)
            (dn / "2026-12-25-ok.txt").write_text("正常日记内容", encoding="utf-8")
            (root / "config.env").write_text("SECRET=1", encoding="utf-8")
            lock = FileLock(str(root / "g.lock"))

            # GL-DIARY-DECOUPLE: all read_diary attempts are rejected and DailyNote is never exposed
            for folder, fname in [
                ("观澜", "2026-12-25-ok.txt"),
                ("观澜", "../config.env"),
                ("观澜", "..\\config.env"),
                ("../Plugin", "config.env"),
                ("其他Agent", "2026-12-25-ok.txt"),
                ("观澜", "evil.py"),
            ]:
                bad = ga.growth_archive_command(root, lock, params={"action": "read_diary", "folder": folder, "filename": fname})
                self.assertEqual(bad["status"], "rejected", f"should reject {(folder, fname)}")
                self.assertEqual(bad["reason"], "unknown_growth_archive_action")

            ov = ga.growth_archive_command(root, lock, params={"action": "overview"})
            self.assertNotIn("knowledge_diaries", ov["cabinets"])
            tl = ga.growth_archive_command(root, lock, params={"action": "timeline", "symbol": "601298"})
            self.assertTrue(all(ev.get("kind") != "diary" for ev in tl["events"]))

            # Explicit empty request_id rejected; replay & conflict enforced
            bad_rid = ga.growth_archive_command(root, lock, params={
                "action": "evaluate", "actor": "agent", "target_kind": "judgment",
                "target_id": "jdg.x", "process_score": 4, "note": "测试", "request_id": "",
            })
            self.assertEqual(bad_rid["status"], "rejected")
            self.assertEqual(bad_rid["reason"], "invalid_request_id")

            p = {
                "action": "evaluate", "actor": "agent", "target_kind": "judgment",
                "target_id": "jdg.x", "process_score": 4, "note": "原评价", "request_id": "req.fixed.1",
            }
            first = ga.growth_archive_command(root, lock, params=p)
            replay = ga.growth_archive_command(root, lock, params=p)
            conflict = ga.growth_archive_command(root, lock, params={**p, "note": "篡改评价"})
            self.assertFalse(first["replayed"])
            self.assertTrue(replay["replayed"])
            self.assertEqual(conflict["status"], "conflict")

    def test_growth_v2_legacy_23c_join_exit_quality_pending_and_1930_claim(self):
        import gl_catalyst_review as gcr
        from datetime import datetime, timedelta, timezone
        china = timezone(timedelta(hours=8))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "g.lock"))
            # Legacy judgments without judgment_id + _meta lines + v1/v2 results
            (root / "judgments.jsonl").write_text("\n".join([
                json.dumps({"_meta": "header"}),
                json.dumps({"symbol": "600001", "timestamp": "2026-12-01T15:00:00+08:00", "time_window_end": "2026-12-10", "direction": "up", "probability": 0.7, "model_version": "m1", "thesis": "legacy miss 1"}),
                json.dumps({"symbol": "600002", "timestamp": "2026-12-01T15:00:00+08:00", "time_window_end": "2026-12-10", "direction": "up", "probability": 0.7, "model_version": "m1", "thesis": "legacy miss 2"}),
                json.dumps({"symbol": "600003", "timestamp": "2026-12-01T15:00:00+08:00", "time_window_end": "2026-12-10", "direction": "up", "probability": 0.7, "model_version": "m1", "thesis": "legacy miss 3"}),
                json.dumps({"symbol": "600004", "timestamp": "2026-12-01T15:00:00+08:00", "time_window_end": "2026-12-10", "direction": "flat", "probability": 0.5, "model_version": "m1", "thesis": "v2 hit"}),
            ]) + "\n", encoding="utf-8")
            (root / "results.jsonl").write_text("\n".join([
                json.dumps({"_example": True}),
                json.dumps({"symbol": "600001", "window_end": "2026-12-10", "actual_direction": "down", "timestamp": "2026-12-11T21:00:00+08:00"}),
                json.dumps({"symbol": "600002", "window_end": "2026-12-10", "actual_direction": "flat", "timestamp": "2026-12-11T21:00:00+08:00"}),
                json.dumps({"symbol": "600003", "window_end": "2026-12-10", "actual_direction": "down", "timestamp": "2026-12-11T21:00:00+08:00"}),
                json.dumps({"symbol": "600004", "window_end": "2026-12-10", "result_schema_version": 2, "horizon_direction": "flat", "actual_direction": "down", "timestamp": "2026-12-11T21:00:00+08:00"}),
            ]) + "\n", encoding="utf-8")
            # Exit quality decision/settlement pair
            (root / "exit_lifecycle.jsonl").write_text(json.dumps({
                "record_type": "assessment", "assessment_id": "asm.1", "event_id": "evt.1",
                "symbol": "600001", "action": "hold", "recorded_at": "2026-12-05T15:00:00+08:00",
            }) + "\n", encoding="utf-8")
            (root / "exit_quality_ledger.jsonl").write_text("\n".join([
                json.dumps({"record_type": "exit_quality_decision", "quality_id": "exq.1", "source_assessment_id": "asm.1", "decision": "hold", "decision_date": "2026-12-05"}),
                json.dumps({"record_type": "exit_quality_settlement", "quality_id": "exq.1", "all_settled": False, "horizons": {"d5": {"hold_increment_net_pct": -1.5}}, "settled_at": "2026-12-15T19:30:00+08:00"}),
            ]) + "\n", encoding="utf-8")

            ov = ga.growth_archive_command(root, lock, params={"action": "overview"})
            s1 = ov["growth_scorecard"]["stage1_calibration"]
            self.assertEqual(s1["matched_count"], 4)
            self.assertEqual(s1["observed_hit_rate_pct"], 25.0)
            self.assertEqual(ov["growth_scorecard"]["stage4_alignment"]["exit_settled_count"], 1)

            csc = ga.build_calibration_self_check(root, direction="up", probability=0.7)
            self.assertTrue(csc["overconfidence_warning"])

            # Pending self-reviews includes settled judgments & settled exit_assessment
            pr = ga.growth_archive_command(root, lock, params={"action": "pending_reviews", "limit": 10})
            self.assertEqual(pr["total_pending"], 5)
            self.assertEqual(pr["high_priority_miss_count"], 3)

            # 19:30 claim_due_wakeup with include_growth_reviews=True claims self-reviews even with 0 positions/catalysts
            claim = gcr.claim_due_wakeup(
                root, lock,
                now=datetime(2026, 12, 25, 19, 35, tzinfo=china),
                check_time="19:30",
                include_growth_reviews=True,
            )
            self.assertEqual(claim["status"], "claimed")
            self.assertEqual(len(claim["items"]), 0)
            self.assertEqual(len(claim["review_items"]), 5)

            # Ingest trade review hypothesis -> idempotent trial lesson
            ing1 = ga.ingest_trade_review_hypothesis(
                root, lock,
                review_report={"status": "recorded", "replayed": False, "review_id": "rev.test.01", "symbol": "600001"},
                params={"lesson_hypothesis": "高波动财报前不追高放量突破"},
            )
            ing2 = ga.ingest_trade_review_hypothesis(
                root, lock,
                review_report={"status": "recorded", "replayed": False, "review_id": "rev.test.01", "symbol": "600001"},
                params={"lesson_hypothesis": "高波动财报前不追高放量突破"},
            )
            self.assertEqual(ing1["status"], "ok")
            self.assertFalse(ing1["replayed"])
            self.assertTrue(ing2["replayed"])
            self.assertEqual(ing1["record"]["stage"], "trial")

            # After agent evaluates one judgment, it disappears from pending_self_reviews
            first_j = next(x for x in pr["items"] if x["target_kind"] == "judgment")
            ga.growth_archive_command(root, lock, params={
                "action": "evaluate", "actor": "agent", "target_kind": "judgment",
                "target_id": first_j["target_id"], "symbol": first_j["symbol"],
                "process_score": 2, "quadrant": "bad_process_bad_outcome", "note": "忽视资金流出",
            })
            pr_after = ga.growth_archive_command(root, lock, params={"action": "pending_reviews", "limit": 10})
            self.assertEqual(pr_after["total_pending"], 4)

    def test_catalyst_overview_isolates_shared_catalyst_id_across_positions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / ".gl_growth.lock"))
            cat_rows = [
                {
                    "op": "resolve",
                    "domain": "real",
                    "position_id": "pos.real.sf",
                    "symbol": "002352",
                    "catalyst_id": "legacy_plan_date:2026-12-18",
                    "due_date": "2026-12-18",
                    "state": "verified",
                    "title": "顺丰经营简报",
                    "summary": "11月速运单票收入14.12元",
                    "resolution": {
                        "verdict": "in_line",
                        "disclosure_title": "顺丰控股2026年11月经营简报",
                        "summary": "11月速运单票收入14.12元",
                    },
                },
                {
                    "op": "defer",
                    "domain": "real",
                    "position_id": "pos.real.sm",
                    "symbol": "601225",
                    "catalyst_id": "legacy_plan_date:2026-12-18",
                    "due_date": "2026-12-18",
                    "state": "open",
                    "next_check_date": "2026-12-26",
                    "title": "陕煤月度运营数据",
                    "note": "11月煤炭产量1512万吨",
                },
            ]
            (root / "catalyst_reviews.jsonl").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in cat_rows) + "\n",
                encoding="utf-8",
            )
            ov = ga.growth_archive_command(root, lock, params={"action": "overview"})
            cats = ov["cabinets"]["catalyst_verifications"]
            self.assertEqual(len(cats), 2)
            by_sym = {c["symbol"]: c for c in cats}
            self.assertIn("002352", by_sym)
            self.assertIn("601225", by_sym)
            self.assertNotEqual(by_sym["002352"]["target_id"], by_sym["601225"]["target_id"])
            self.assertEqual(by_sym["002352"]["status"], "verified")
            self.assertEqual(by_sym["002352"]["verdict"], "in_line")
            self.assertEqual(by_sym["002352"]["disclosure_title"], "顺丰控股2026年11月经营简报")
            self.assertEqual(by_sym["601225"]["status"], "open")
            self.assertEqual(by_sym["601225"]["next_check_date"], "2026-12-26")
            self.assertEqual(by_sym["601225"]["summary"], "11月煤炭产量1512万吨")
            self.assertNotIn("速运", str(by_sym["601225"]["summary"]))


if __name__ == "__main__":
    unittest.main()
