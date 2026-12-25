# -*- coding: utf-8 -*-
"""Zero-mock cross-module integration & adversarial regression tests for GPT audit (2026-12-26).

Covers all 7 findings from the independent source review:
1. routine_worker.prepare_blind_eval real import & call to gl_blind_eval.blind_eval_dispatch.
2. gl_exit_policy missing quote/history NEVER falls back to avg_cost to trigger fake hard-stop exit_all.
3. gl_exit_experiments day-0 entry close used as prev_raw (exact fee-inclusive net return check for 10.50/10.00/9.50/9.20).
4. gl_catalyst_review -> gl_exit_lifecycle -> gl_exit_policy Path 5 real wiring (due + falsified + below expectation).
5. gl_blind_eval.seal_from_pool strict date alignment (rejects stale pool & missing same-day market evidence).
6. gl_blind_eval.build_blind_monthly_report anti-false-positive (30/30 all veto -> skill=0, 29 agree + 1 veto -> descriptive).
7. gl_growth_archive stricter promotion gate (3 supports across >=2 distinct contexts) & HTTPS Tushare URL.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from filelock import FileLock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gl_blind_eval as be  # noqa: E402
import gl_catalyst_review as cr  # noqa: E402
import gl_exit_experiments as ex  # noqa: E402
import gl_exit_lifecycle as lc  # noqa: E402
import gl_exit_policy as ep  # noqa: E402
import gl_growth_archive as ga  # noqa: E402
import gl_research_history as rh  # noqa: E402
import kline_archive  # noqa: E402
import routine_worker as rw  # noqa: E402

_CST = timezone(timedelta(hours=8))


def _write_day_kline(md: Path, day8: str, rows: list[list]) -> None:
    md.mkdir(parents=True, exist_ok=True)
    doc = {
        "fields": ["ts_code", "open", "high", "low", "close", "pre_close", "vol", "amount"],
        "items": rows,
    }
    (md / f"kline_daily_{day8}.json").write_text(json.dumps(doc), encoding="utf-8")
    (md / f"adj_factor_{day8}.json").write_text(
        json.dumps({"fields": ["ts_code", "adj_factor"], "items": [[r[0], 1.0] for r in rows]}),
        encoding="utf-8",
    )


class GptAudit20261226Tests(unittest.TestCase):
    def test_01_prepare_blind_eval_uses_real_blind_eval_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "market_data").mkdir()
            # Zero-mock call (no blind_fn injected!)
            res = rw.prepare_blind_eval(
                root,
                date_str="2026-12-25",
                cal_fn=lambda _r, _d: {"is_trading_day": True, "verified": True, "source": "test"},
            )
            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["sealed_attempted"])
            self.assertEqual(res["active_count"], 0)
            self.assertEqual(res["seal_status"], "unavailable")

    def test_02_missing_price_never_triggers_fake_hard_stop_using_cost(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "t.lock"), timeout=5)
            (root / "positions.json").write_text(json.dumps({
                "positions": [{
                    "position_id": "pos.real.1",
                    "symbol": "600001",
                    "name": "测试甲",
                    "shares": 200,
                    "cost": 10.0,
                    "stop_loss": 10.5,
                    "target": 13.0,
                    "status": "active",
                    "entry_date": "2026-12-10",
                }],
            }), encoding="utf-8")
            (root / "trades.json").write_text("[]", encoding="utf-8")

            # No quote and no SQLite bars -> must NOT fall back to cost=10.0 <= stop=10.5
            snap_miss = lc.build_position_lifecycle(
                root, lock, domain="real", symbol="600001",
                now=datetime(2026, 12, 26, 10, 0, tzinfo=_CST),
            )
            ev_miss = ep.evaluate_exit_paths(snap_miss)
            self.assertFalse(ev_miss["price_available"])
            self.assertIsNone(ev_miss["reference_price"])
            self.assertEqual(ev_miss["primary_action"], "await_price_verification")
            self.assertFalse(ev_miss["hard_discipline_override"])
            self.assertEqual(ev_miss["recommended_sell_shares"], 0)
            self.assertEqual(ev_miss["paths"]["path_1_hard_discipline"]["status"], "price_unavailable")

            # Valid quote 12.0 -> holds normally
            snap_ok = lc.build_position_lifecycle(
                root, lock, domain="real", symbol="600001",
                quote={"price": 12.0, "时间戳": "2026-12-26T10:00:00+08:00"},
                now=datetime(2026, 12, 26, 10, 0, tzinfo=_CST),
            )
            ev_ok = ep.evaluate_exit_paths(snap_ok)
            self.assertTrue(ev_ok["price_available"])
            self.assertEqual(ev_ok["primary_action"], "hold")

    def test_03_single_trade_experiment_exact_day0_return_no_fake_split(self):
        # 10.00 open buy 1000 shares, day-0 closes at [10.50, 10.00, 9.50, 9.20] and stays flat with no ex-right.
        from gl_event_backtest import calc_buy_fee, calc_sell_fee
        expected_map = {}
        for day0_cl in (10.50, 10.00, 9.50, 9.20):
            cost = 1000 * 10.00 + calc_buy_fee(1000 * 10.00)
            gross = 1000 * day0_cl
            proceeds = gross - calc_sell_fee(gross)
            expected_map[day0_cl] = round((proceeds / cost - 1.0) * 100.0, 4)

        days = [f"202611{d:02d}" for d in range(1, 20)]
        for day0_cl, exp_ret in expected_map.items():
            bars_by_day = []
            by_day = {}
            for i, d in enumerate(days):
                if i == 1:
                    bar = (10.0, max(10.0, day0_cl), min(10.0, day0_cl), day0_cl, 10.0, 10000.0, 100000.0)
                elif i == 0:
                    bar = (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)
                else:
                    bar = (day0_cl, day0_cl, day0_cl, day0_cl, day0_cl, 10000.0, 100000.0)
                bars_by_day.append({"600001.SH": bar})
                by_day[d] = {"exit_feats": {"600001.SH": (50.0, 0.2, day0_cl)}}
            bundle = {"days": days, "bars_by_day": bars_by_day}
            pre = {"by_day": by_day}
            res = ex._simulate_single_trade(bundle, pre, 0, "600001.SH", "time_10d", slot_budget=10010.0)
            self.assertIsNotNone(res)
            self.assertAlmostEqual(res["net_ret_pct"], exp_ret, places=2, msg=f"day0_cl={day0_cl}")

    def test_04_catalyst_real_wiring_into_lifecycle_and_exit_policy_path5(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "t.lock"), timeout=5)
            now_dt = datetime(2026, 12, 26, 10, 0, tzinfo=_CST)
            (root / "positions.json").write_text(json.dumps({
                "positions": [{
                    "position_id": "pos.real.cat1",
                    "symbol": "600001",
                    "name": "测试甲",
                    "shares": 200,
                    "cost": 10.0,
                    "stop_loss": 9.0,
                    "target": 12.0,
                    "status": "active",
                    "entry_date": "2026-12-01",
                }],
            }), encoding="utf-8")
            (root / "trades.json").write_text("[]", encoding="utf-8")

            # Add an overdue open catalyst (upsert requires hypothesis)
            up = cr.catalyst_review_command(root, lock, symbol="600001", params={
                "action": "upsert", "domain": "real", "position_id": "pos.real.cat1",
                "title": "订单进展公告", "hypothesis": "预计如期披露大单进展",
                "due_date": "2026-12-26", "request_id": "cat.up.1",
            }, now=now_dt)
            self.assertEqual(up["status"], "recorded", msg=f"up={up}")
            cid = up["item"]["catalyst_id"]

            snap1 = lc.build_position_lifecycle(
                root, lock, domain="real", symbol="600001",
                quote={"price": 10.5, "时间戳": "2026-12-26T10:00:00+08:00"},
                now=now_dt,
            )
            self.assertIsNotNone(snap1["catalyst_summary"])
            self.assertTrue(snap1["catalyst_summary"]["catalyst_due"])
            ev1 = ep.evaluate_exit_paths(snap1)
            flags1 = ev1["paths"]["path_5_thesis_and_structure_invalidation"]["invalidation_flags"]
            self.assertIn("催化复核已到期未核", flags1)

            # Resolve as invalidated -> Path 5 must flag falsified catalyst
            rs = cr.catalyst_review_command(root, lock, symbol="600001", params={
                "action": "resolve", "domain": "real", "position_id": "pos.real.cat1",
                "catalyst_id": cid, "outcome": "verified", "verdict": "invalidated",
                "disclosure_title": "关于取消合作公告", "disclosure_date": "2026-12-26",
                "disclosure_source": "上交所公告", "summary": "原催化逻辑取消",
                "request_id": "cat.rs.1",
            }, now=now_dt)
            self.assertEqual(rs["status"], "recorded")

            snap2 = lc.build_position_lifecycle(
                root, lock, domain="real", symbol="600001",
                quote={"price": 10.5, "时间戳": "2026-12-26T10:00:00+08:00"},
                now=now_dt,
            )
            self.assertEqual(snap2["catalyst_summary"]["falsified_count"], 1)
            ev2 = ep.evaluate_exit_paths(snap2)
            flags2 = ev2["paths"]["path_5_thesis_and_structure_invalidation"]["invalidation_flags"]
            self.assertIn("存在已证伪催化事项", flags2)

    def test_05_seal_from_pool_rejects_stale_pool_and_missing_same_day_price(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = root / "market_data"
            md.mkdir()
            (md / "final_pool_20260110.json").write_text(json.dumps({
                "_meta": {"trade_date": "20260110"},
                "items": [{"code": "600001", "name": "测试甲"}],
            }), encoding="utf-8")

            # Requesting 20260113 when only 20260110 pool exists MUST return unavailable
            stale = be.seal_from_pool(root, as_of_date="20260113", market_data_dir=md)
            self.assertEqual(stale["status"], "unavailable")
            self.assertEqual(stale["reason"], "pool_not_ready_for_date")

            # Requesting 20260110 without same-day market evidence MUST NOT seal BLIND_READY
            no_ev = be.seal_from_pool(root, as_of_date="20260110", market_data_dir=md)
            self.assertEqual(no_ev["status"], "unavailable")
            self.assertEqual(no_ev["reason"], "same_day_market_evidence_missing")

            # Providing 20260110 kline allows clean sealing
            _write_day_kline(md, "20260110", [["600001.SH", 10.0, 10.2, 9.9, 10.1, 10.0, 1000.0, 10000.0]])
            ok = be.seal_from_pool(root, as_of_date="20260110", market_data_dir=md)
            self.assertEqual(ok["status"], "ok")
            self.assertEqual(ok["sealed_count"], 1)

    def test_06_blind_report_blocks_all_veto_and_single_disagreement_false_positives(self):
        # Case A: 30 samples, all vetoed, all lose -> random baseline == mean_all, skill == 0 -> NO_POSITIVE_INCREMENT
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for idx in range(30):
                oid = f"allv_{idx:02d}"
                day_iso = f"2026-11-{2 + (idx % 10):02d}"
                dl = f"{day_iso}T23:59:00+08:00"
                ev_at = f"{day_iso}T21:00:00+08:00"
                be.seal_opportunity(
                    root, opportunity_id=oid, request_id=f"s_{oid}", symbol=f"60{idx:04d}",
                    as_of_date=day_iso, source_bucket="rule_candidate",
                    raw_facts={"symbol": f"60{idx:04d}", "close": 10.0},
                    q_baseline={"action": "include"}, judgment_deadline=dl,
                )
                be.record_first_judgment(
                    root, opportunity_id=oid, request_id=f"i_{oid}", action="veto",
                    thesis="t", counterevidence="c", falsifier="f", evaluated_at=ev_at,
                )
                be.reveal_q_baseline(root, opportunity_id=oid, request_id=f"rq_{oid}", evaluated_at=ev_at)
                be.reveal_and_record_comparison(
                    root, opportunity_id=oid, request_id=f"h_{oid}", branch="H",
                    action="veto", thesis="c", evaluated_at=ev_at,
                )
                be._append_event(root, {
                    "phase": "OUTCOME", "opportunity_id": oid, "horizon": 20,
                    "outcome_status": "matured", "net_return_pct": -5.0,
                    "recorded_at": "2026-12-20T16:00:00+08:00",
                })
            rep_a = be.build_blind_monthly_report(root, horizon=20, random_trials=200)
            self.assertEqual(rep_a["verdict"], "NO_POSITIVE_INCREMENT")
            self.assertAlmostEqual(rep_a["paired_summary"]["skill_over_random_pct"], 0.0, places=4)
            self.assertEqual(rep_a["paired_summary"]["unique_symbols"], 30)

        # Case B: 30 samples, 29 agree + 1 lucky veto -> INSUFFICIENT_DISAGREEMENT_OR_DIVERSITY_DESCRIPTIVE_ONLY
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for idx in range(30):
                oid = f"onev_{idx:02d}"
                day_iso = f"2026-11-{2 + (idx % 10):02d}"
                dl = f"{day_iso}T23:59:00+08:00"
                ev_at = f"{day_iso}T21:00:00+08:00"
                act = "veto" if idx == 0 else "include"
                ret = -10.0 if idx == 0 else 1.0
                be.seal_opportunity(
                    root, opportunity_id=oid, request_id=f"s_{oid}", symbol=f"60{idx:04d}",
                    as_of_date=day_iso, source_bucket="rule_candidate",
                    raw_facts={"symbol": f"60{idx:04d}", "close": 10.0},
                    q_baseline={"action": "include"}, judgment_deadline=dl,
                )
                be.record_first_judgment(
                    root, opportunity_id=oid, request_id=f"i_{oid}", action=act,
                    thesis="t", counterevidence="c", falsifier="f", evaluated_at=ev_at,
                )
                be.reveal_q_baseline(root, opportunity_id=oid, request_id=f"rq_{oid}", evaluated_at=ev_at)
                be.reveal_and_record_comparison(
                    root, opportunity_id=oid, request_id=f"h_{oid}", branch="H",
                    action=act, thesis="c", evaluated_at=ev_at,
                )
                be._append_event(root, {
                    "phase": "OUTCOME", "opportunity_id": oid, "horizon": 20,
                    "outcome_status": "matured", "net_return_pct": ret,
                    "recorded_at": "2026-12-20T16:00:00+08:00",
                })
            rep_b = be.build_blind_monthly_report(root, horizon=20, random_trials=200)
            self.assertEqual(rep_b["verdict"], "INSUFFICIENT_DISAGREEMENT_OR_DIVERSITY_DESCRIPTIVE_ONLY")
            self.assertEqual(rep_b["paired_summary"]["disagreement_count"], 1)

    def test_07_tushare_history_uses_https_and_growth_requires_3_supports_2_contexts(self):
        self.assertTrue(rh.TUSHARE_URL.startswith("https://"))
        self.assertEqual(ga.MIN_SUPPORTS_FOR_ACTIVE, 3)
        self.assertEqual(ga.MIN_DISTINCT_CONTEXTS_FOR_ACTIVE, 2)


if __name__ == "__main__":
    unittest.main()
