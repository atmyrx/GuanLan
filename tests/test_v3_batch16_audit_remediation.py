# -*- coding: utf-8 -*-
"""Batch 16 adversarial regression suite for GPT 2026-12-24 audit remediation.

Covers:
1. Snapshot schema includes explicit `pe_ttm` and `pb`.
2. Left pool never aliases static `pe` into `pe_ttm`, enriches from same-day SQLite,
   reports `sqlite_3y_pct_partial` + `valuation_coverage` + `sqlite_latest_date` + `valuation_hit_by`.
3. Blind eval deterministic stratified sampling across `final_pool` + `left_pool`.
4. Blind eval temporal deadline locks, post-outcome rejections, two-step `reveal_q` -> `H`,
   `I2` blocked after reveal, and strict report exclusion of contaminated/late samples.
5. Blind eval n=30 verdict gate requires `skill_over_random_pct > 0` + date-clustered CI95.
6. `gl_screening.bear_exemption_check` empirical_note aligns dynamically with `docs/ablation_summary_v1.json`.
7. `paper_trading.evaluate_paper_admission` unifies new-risk admission vs existing-position management.
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_blind_eval as be
import gl_left_pool as lp
import gl_screening as gs
import market_filter
import market_snapshot
import paper_trading as pt


def _gen_weekdays(n: int = 65, start: date = date(2026, 9, 1)) -> list[str]:
    out = []
    cur = start
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=1)
    return out


def _write_kline_day(md: Path, day: str, rows: list[list]) -> None:
    payload = {
        "_meta": {"trade_date": day, "rows": len(rows)},
        "fields": ["ts_code", "open", "high", "low", "close", "pre_close", "vol", "amount"],
        "items": rows,
    }
    (md / f"kline_daily_{day}.json").write_text(json.dumps(payload), encoding="utf-8")


class TestBatch16AuditRemediation(unittest.TestCase):
    def test_market_snapshot_requests_pe_ttm_and_pb_and_validates(self):
        self.assertIn("pe_ttm", market_snapshot.FIELDS_DAILY.split(","))
        self.assertIn("pb", market_snapshot.FIELDS_DAILY.split(","))
        self.assertIn("pe", market_snapshot.FIELDS_DAILY.split(","))
        payload = {
            "_meta": {"trade_date": "20261224", "rows": 1},
            "fields": ["ts_code", "close", "total_mv", "circ_mv", "pe", "pe_ttm", "pb"],
            "items": [["600000.SH", 10.0, 2000000.0, 1800000.0, 6.2, 5.8, 0.55]],
        }
        rows = market_filter.load_snapshot("20261224", payload=payload)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pe"], 6.2)
        self.assertEqual(rows[0]["pe_ttm"], 5.8)
        self.assertEqual(rows[0]["pb"], 0.55)

    def test_left_pool_no_static_pe_aliasing_sqlite_enrichment_and_partial_meta(self):
        with tempfile.TemporaryDirectory() as td:
            md = Path(td)
            days = _gen_weekdays(65)
            last_day = days[-1]

            sq_path = md / "research_history_v1.sqlite"
            con = sqlite3.connect(sq_path)
            con.execute(
                "CREATE TABLE daily_basic (trade_date TEXT, ts_code TEXT, total_mv REAL, circ_mv REAL, pe_ttm REAL, pb REAL)"
            )
            con.execute(
                "CREATE INDEX idx_daily_basic_ts_date_cov ON daily_basic(ts_code, trade_date, pe_ttm, pb)"
            )
            for i, d in enumerate(days):
                # 600001: SQLite has real pe_ttm & pb on all days (lowest on last day)
                pe_v = 8.0 if i == len(days) - 1 else (12.0 + i * 0.1)
                pb_v = 0.8 if i == len(days) - 1 else (1.5 + i * 0.01)
                con.execute("INSERT INTO daily_basic VALUES (?, '600001.SH', 3000000.0, 3000000.0, ?, ?)", (d, pe_v, pb_v))
                # 600002: SQLite has pe_ttm only (pb NULL) on all days -> partial coverage
                con.execute("INSERT INTO daily_basic VALUES (?, '600002.SH', 3000000.0, 3000000.0, ?, NULL)", (d, pe_v))
                # Pullback prices on last 2 days
                if i < 62:
                    o, c, pc = 10.0, 10.0, 10.0
                else:
                    pc = 10.0 if i == 62 else 9.3
                    o, c = 9.3, 9.2
                _write_kline_day(md, d, [
                    ["600001.SH", o, max(o, c), min(o, c), c, pc, 500.0, 10000.0],
                    ["600002.SH", o, max(o, c), min(o, c), c, pc, 500.0, 10000.0],
                ])
            con.commit()
            con.close()

            # Legacy daily_basic JSON with ONLY static `pe` (no pe_ttm, no pb):
            # static pe=99.0 must NEVER block SQLite real pe_ttm=8.0!
            (md / f"daily_basic_{last_day}.json").write_text(json.dumps({
                "_meta": {"trade_date": last_day},
                "fields": ["ts_code", "close", "total_mv", "circ_mv", "pe"],
                "items": [
                    ["600001.SH", 9.2, 3000000.0, 3000000.0, 99.0],
                    ["600002.SH", 9.2, 3000000.0, 3000000.0, 88.0],
                ],
            }), encoding="utf-8")

            # Case A: with 600001 having pb and 600002 missing pb -> sqlite_3y_pct
            res = lp.build_left_pool(
                last_day, data_dir=md, fina_codes={"600001.SH", "600002.SH"},
                sqlite_path=sq_path, write_file=False,
            )
            self.assertEqual(res["status"], "ok")
            meta = res["_meta"]
            self.assertEqual(meta["valuation_basis"], "sqlite_3y_pct")
            self.assertEqual(meta["sqlite_latest_date"], last_day)
            cov = meta["valuation_coverage"]
            self.assertEqual(cov["qm_pullback_total"], 2)
            self.assertEqual(cov["qm_pe_pct_count"], 2)
            self.assertEqual(cov["qm_pb_pct_count"], 1)

            by_code = {it["code"]: it for it in res["quality_mispriced"]}
            self.assertEqual(by_code["600001"]["metrics"]["pe_static"], 99.0)
            self.assertEqual(by_code["600001"]["metrics"]["pe_ttm"], 8.0)
            self.assertEqual(by_code["600001"]["metrics"]["pe_ttm_source"], "sqlite_same_day")
            self.assertEqual(by_code["600001"]["metrics"]["pb"], 0.8)
            self.assertEqual(by_code["600001"]["metrics"]["pb_source"], "sqlite_same_day")
            self.assertEqual(by_code["600001"]["metrics"]["valuation_hit_by"], "pe_and_pb_pct_3y")
            self.assertIsNone(by_code["600002"]["metrics"]["pb"])
            self.assertEqual(by_code["600002"]["metrics"]["valuation_hit_by"], "pe_pct_3y")

            # Case B: only 600002 (missing pb) -> sqlite_3y_pct_partial
            res_partial = lp.build_left_pool(
                last_day, data_dir=md, fina_codes={"600002.SH"},
                sqlite_path=sq_path, write_file=False,
            )
            self.assertEqual(res_partial["_meta"]["valuation_basis"], "sqlite_3y_pct_partial")

            # Case C: no SQLite & JSON only has static pe -> pe_ttm MUST stay None (never aliased)
            res_no_sq = lp.build_left_pool(
                last_day, data_dir=md, fina_codes={"600001.SH"},
                sqlite_path=md / "missing.sqlite", write_file=False,
            )
            self.assertEqual(res_no_sq["_meta"]["valuation_basis"], "daily_basic_fallback")
            self.assertEqual(res_no_sq["_meta"]["valuation_coverage"]["pe_ttm_count"], 0)
            self.assertEqual(res_no_sq["_meta"]["valuation_coverage"]["pe_static_count"], 2)
            self.assertEqual(res_no_sq["quality_mispriced"], [])

    def test_blind_eval_stratified_sampling_and_replay(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = root / "market_data"
            md.mkdir()
            days = _gen_weekdays(25)
            last_day = days[-1]
            trend_syms = [f"60000{i}" for i in range(1, 7)]
            left_syms = [f"30000{i}" for i in range(1, 7)]
            all_syms = trend_syms + left_syms
            for i, d in enumerate(days):
                rows = [
                    [f"{s}.{'SH' if s.startswith('6') else 'SZ'}", 10.0, 10.4, 9.8, 10.0 + (i % 3) * 0.1, 10.0, 1000.0, 10000.0]
                    for s in all_syms
                ]
                _write_kline_day(md, d, rows)
            (md / f"daily_basic_{last_day}.json").write_text(json.dumps({
                "_meta": {"trade_date": last_day},
                "fields": ["ts_code", "close", "total_mv", "circ_mv", "pe_ttm", "pb"],
                "items": [
                    [f"{s}.{'SH' if s.startswith('6') else 'SZ'}", 10.1, 2000000.0, 2000000.0, 12.0, 1.5]
                    for s in all_syms
                ],
            }), encoding="utf-8")
            (md / f"final_pool_{last_day}.json").write_text(json.dumps({
                "_meta": {"trade_date": last_day},
                "items": [{"code": s} for s in trend_syms],
            }), encoding="utf-8")
            (md / f"left_pool_{last_day}.json").write_text(json.dumps({
                "_meta": {"trade_date": last_day},
                "items": [{"code": s} for s in left_syms],
            }), encoding="utf-8")

            r1 = be.seal_from_pool(root, as_of_date=last_day, market_data_dir=md, sampling_seed=42)
            self.assertEqual(r1["status"], "ok")
            self.assertEqual(r1["sealed_count"], 4)
            self.assertEqual(r1["sampling"]["method"], "stratified_seeded_random")
            self.assertEqual(r1["sampling"]["selected_from_trend"], 2)
            self.assertEqual(r1["sampling"]["selected_from_left"], 2)
            picked1 = [it["symbol"] for it in r1["items"]]
            self.assertNotEqual(picked1, trend_syms[:4])

            r2 = be.seal_from_pool(root, as_of_date=last_day, market_data_dir=md, sampling_seed=42)
            self.assertEqual(r2["sealed_count"], 0)
            self.assertEqual(r2["replayed_count"], 4)
            self.assertEqual([it["symbol"] for it in r2["items"]], picked1)

    def test_blind_eval_temporal_contamination_and_reveal_order_locks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Friday 2026-12-18 -> default deadline Monday 2026-12-21T09:25:00+08:00
            s_ok = be.seal_opportunity(
                root, opportunity_id="op_ok", request_id="s1", symbol="600001",
                as_of_date="2026-12-18", source_bucket="rule_candidate",
                raw_facts={"symbol": "600001", "close": 10.0},
                q_baseline={"action": "include"},
            )
            self.assertEqual(s_ok["judgment_deadline"], "2026-12-21T09:25:00+08:00")

            # Late first judgment rejected
            late_i = be.record_first_judgment(
                root, opportunity_id="op_ok", request_id="i_late",
                action="veto", thesis="t", counterevidence="c", falsifier="f",
                evaluated_at="2026-12-21T09:26:00+08:00",
            )
            self.assertEqual(late_i["status"], "rejected")
            self.assertEqual(late_i["reason"], "judgment_deadline_passed")

            # On-time I succeeds
            ok_i = be.record_first_judgment(
                root, opportunity_id="op_ok", request_id="i_ok",
                action="veto", thesis="t", counterevidence="c", falsifier="f",
                evaluated_at="2026-12-20T22:00:00+08:00",
            )
            self.assertEqual(ok_i["status"], "recorded")

            # H before reveal_q rejected
            h_no_q = be.reveal_and_record_comparison(
                root, opportunity_id="op_ok", request_id="h_no_q", branch="H",
                action="veto", thesis="no reveal", evaluated_at="2026-12-20T22:10:00+08:00",
            )
            self.assertEqual(h_no_q["reason"], "baseline_not_revealed_yet")

            # Late reveal_q rejected
            rq_late = be.reveal_q_baseline(
                root, opportunity_id="op_ok", request_id="rq_late",
                evaluated_at="2026-12-21T10:00:00+08:00",
            )
            self.assertEqual(rq_late["reason"], "judgment_deadline_passed")

            # On-time reveal_q succeeds -> then I2 is blocked, H works
            rq_ok = be.reveal_q_baseline(
                root, opportunity_id="op_ok", request_id="rq_ok",
                evaluated_at="2026-12-20T22:15:00+08:00",
            )
            self.assertEqual(rq_ok["status"], "revealed")
            i2_after = be.reveal_and_record_comparison(
                root, opportunity_id="op_ok", request_id="i2_after", branch="I2",
                action="veto", thesis="after reveal", evaluated_at="2026-12-20T22:20:00+08:00",
            )
            self.assertEqual(i2_after["reason"], "baseline_already_revealed")

            # Late H rejected
            h_late = be.reveal_and_record_comparison(
                root, opportunity_id="op_ok", request_id="h_late", branch="H",
                action="veto", thesis="late h", evaluated_at="2026-12-21T09:30:00+08:00",
            )
            self.assertEqual(h_late["reason"], "judgment_deadline_passed")

            # 2. Contaminated opportunity blocked at judge
            s_bad = be.seal_opportunity(
                root, opportunity_id="op_bad", request_id="s_bad", symbol="600002",
                as_of_date="2026-12-18", source_bucket="rule_candidate",
                raw_facts={"symbol": "600002", "events": ["verdict=PASS"]},
                q_baseline={"action": "include"},
            )
            self.assertEqual(s_bad["blind_status"], "CONTAMINATED")
            j_bad = be.record_first_judgment(
                root, opportunity_id="op_bad", request_id="i_bad",
                action="veto", thesis="t", counterevidence="c", falsifier="f",
                evaluated_at="2026-12-20T22:00:00+08:00",
            )
            self.assertEqual(j_bad["reason"], "opportunity_contaminated")

            # 3. Post-outcome opportunity blocked at judge
            be.seal_opportunity(
                root, opportunity_id="op_matured", request_id="s_mat", symbol="600003",
                as_of_date="2026-11-02", source_bucket="rule_candidate",
                raw_facts={"symbol": "600003", "close": 10.0},
                q_baseline={"action": "include"},
            )
            be._append_event(root, {
                "phase": "OUTCOME", "opportunity_id": "op_matured", "horizon": 20,
                "outcome_status": "matured", "net_return_pct": -5.0,
                "recorded_at": "2026-12-01T16:00:00+08:00",
            })
            j_post = be.record_first_judgment(
                root, opportunity_id="op_matured", request_id="i_post",
                action="veto", thesis="t", counterevidence="c", falsifier="f",
                evaluated_at="2026-11-02T22:00:00+08:00",
            )
            self.assertEqual(j_post["reason"], "outcome_already_recorded")

            # 4. Forcibly injected contaminated & late records MUST be excluded from report paired metrics
            be._append_event(root, {
                "phase": "I", "opportunity_id": "op_bad", "request_id": "hack_i",
                "recorded_at": "2026-12-20T22:00:00+08:00", "action": "veto",
            })
            be._append_event(root, {
                "phase": "H", "opportunity_id": "op_bad", "request_id": "hack_h",
                "recorded_at": "2026-12-20T22:10:00+08:00", "action": "veto",
            })
            be._append_event(root, {
                "phase": "OUTCOME", "opportunity_id": "op_bad", "horizon": 20,
                "outcome_status": "matured", "net_return_pct": -10.0,
                "recorded_at": "2027-01-20T16:00:00+08:00",
            })
            be._append_event(root, {
                "phase": "I", "opportunity_id": "op_matured", "request_id": "hack_i2",
                "recorded_at": "2026-12-05T10:00:00+08:00", "action": "veto",
            })
            be._append_event(root, {
                "phase": "H", "opportunity_id": "op_matured", "request_id": "hack_h2",
                "recorded_at": "2026-12-05T10:05:00+08:00", "action": "veto",
            })

            rep = be.build_blind_monthly_report(root, horizon=20, as_of_now="2026-12-22T10:00:00+08:00")
            self.assertEqual(rep["paired_summary"]["matured_paired_count"], 0)
            self.assertEqual(rep["funnel"]["contaminated_excluded"], 1)
            self.assertEqual(rep["funnel"]["late_judgment_excluded"], 1)

    def test_blind_eval_verdict_requires_positive_skill_over_random_and_ci(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 30 samples across 10 dates; Q includes all, every stock loses -1.0%.
            # Vetoing 15 arbitrarily yields mean_all = +0.5% > 0, random_baseline = +0.5%, skill = 0.0 -> NO_POSITIVE_INCREMENT!
            for idx in range(30):
                oid = f"op_{idx:02d}"
                sym = f"60{idx:04d}"
                day_num = 2 + (idx % 10)
                day_iso = f"2026-11-{day_num:02d}"
                # Ensure weekday for default deadline safety by setting explicit future deadline
                deadline = f"2026-11-{day_num:02d}T23:59:00+08:00"
                eval_at = f"2026-11-{day_num:02d}T21:00:00+08:00"
                act = "veto" if idx < 15 else "include"
                be.seal_opportunity(
                    root, opportunity_id=oid, request_id=f"s_{oid}", symbol=sym,
                    as_of_date=day_iso, source_bucket="rule_candidate",
                    raw_facts={"symbol": sym, "close": 10.0},
                    q_baseline={"action": "include"},
                    judgment_deadline=deadline,
                )
                be.record_first_judgment(
                    root, opportunity_id=oid, request_id=f"i_{oid}", action=act,
                    thesis="t", counterevidence="c", falsifier="f", evaluated_at=eval_at,
                )
                be.reveal_q_baseline(
                    root, opportunity_id=oid, request_id=f"rq_{oid}", evaluated_at=eval_at,
                )
                be.reveal_and_record_comparison(
                    root, opportunity_id=oid, request_id=f"h_{oid}", branch="H",
                    action=act, thesis="confirm", evaluated_at=eval_at,
                )
                be._append_event(root, {
                    "phase": "OUTCOME", "opportunity_id": oid, "horizon": 20,
                    "outcome_status": "matured", "net_return_pct": -1.0,
                    "recorded_at": "2026-12-20T16:00:00+08:00",
                })
            rep = be.build_blind_monthly_report(root, horizon=20, random_trials=200)
            ps = rep["paired_summary"]
            self.assertEqual(ps["matured_paired_count"], 30)
            self.assertEqual(ps["unique_as_of_dates"], 10)
            self.assertGreater(ps["mean_delta_all_pct"], 0.0)
            self.assertAlmostEqual(ps["skill_over_random_pct"], 0.0, places=4)
            self.assertIsInstance(ps["date_clustered_ci95_pct"], list)
            self.assertEqual(len(ps["date_clustered_ci95_pct"]), 2)
            self.assertEqual(rep["verdict"], "NO_POSITIVE_INCREMENT")

    def test_screening_empirical_note_aligns_with_ablation_summary(self):
        with mock.patch.object(gs, "sector_rotation", return_value={}), \
             mock.patch.object(gs, "_guess_sector", return_value="银行"), \
             mock.patch.object(gs, "_sina_kline", return_value=None), \
             mock.patch.object(gs, "_ak_index_daily", return_value=None), \
             mock.patch.object(gs, "get_kline_with_indicators", return_value=None), \
             mock.patch.object(gs, "get_capital_flow", return_value=None):
            res = gs._exemption_check("600000")
        note = res["empirical_note"]
        self.assertIn("2026-12-23-causality-t1-slots", note)
        self.assertIn("P53", note)
        self.assertIn("-53.49%", note)
        self.assertIn("-19.62%", note)
        self.assertNotIn("P80", note)
        self.assertNotIn("-36.18%", note)
        self.assertNotIn("b5226", gs.FRAMEWORK_V4_PARAMS["calibration_20260908"]["source"])
        self.assertNotIn("b5226", gs.FRAMEWORK_V4_PARAMS["calibration_20261211_r43"]["rsi6_keep_source"])

    def test_paper_admission_policy_blocks_new_risk_when_unverified(self):
        positions = [
            {"symbol": "600001", "status": "active", "group": "exp"},
            {"symbol": "600002", "status": "active", "group": "exp"},
            {"symbol": "600003", "status": "active", "group": "exp"},
            {"symbol": "600004", "status": "active", "group": "exp"},
            {"symbol": "600005", "status": "active", "group": "ctrl_b"},
        ]
        adm_warn = pt.evaluate_paper_admission(
            {"status": "WARN", "performance_verified": False, "legacy_basis_symbols": ["600001"]},
            positions,
        )
        self.assertFalse(adm_warn["allow_new_risk"])
        self.assertFalse(adm_warn["allow_new_exp_risk"])
        self.assertTrue(adm_warn["allow_existing_position_management"])
        self.assertIn("reconciliation_status:WARN", adm_warn["block_reasons"])
        self.assertIn("paper_performance_unverified", adm_warn["block_reasons"])
        self.assertIn("legacy_basis_positions:1", adm_warn["block_reasons"])
        self.assertIn("exp_slots_full:4/4", adm_warn["exp_block_reasons"])
        self.assertEqual(adm_warn["group_slots"]["exp"]["available"], 0)
        self.assertEqual(adm_warn["group_slots"]["ctrl_b"]["active"], 1)

        adm_ok = pt.evaluate_paper_admission(
            {"status": "PASS", "performance_verified": True, "legacy_basis_symbols": []},
            positions[:2],
        )
        self.assertTrue(adm_ok["allow_new_risk"])
        self.assertTrue(adm_ok["allow_new_exp_risk"])
        self.assertEqual(adm_ok["group_slots"]["exp"]["available"], 2)

    def test_blind_eval_list_pending_hides_q_baseline_and_skips_expired(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Active clean
            be.seal_opportunity(
                root, opportunity_id="op_active", request_id="sa", symbol="600001",
                as_of_date="2026-12-24", source_bucket="rule_candidate",
                raw_facts={"symbol": "600001", "close": 10.0},
                q_baseline={"action": "include"},
            )
            # Active contaminated (must never appear)
            be.seal_opportunity(
                root, opportunity_id="op_dirty", request_id="sd", symbol="600002",
                as_of_date="2026-12-24", source_bucket="rule_candidate",
                raw_facts={"symbol": "600002", "events": ["verdict=PASS"]},
                q_baseline={"action": "include"},
            )
            # Expired clean (must be skipped by default)
            be.seal_opportunity(
                root, opportunity_id="op_old", request_id="so", symbol="600003",
                as_of_date="2026-12-21", source_bucket="rule_candidate",
                raw_facts={"symbol": "600003", "close": 12.0},
                q_baseline={"action": "include"},
            )

            now_s = "2026-12-24T21:30:00+08:00"
            lp1 = be.list_pending_opportunities(root, as_of_now=now_s)
            self.assertEqual(lp1["active_count"], 1)
            self.assertEqual(lp1["expired_skipped"], 1)
            it1 = lp1["items"][0]
            self.assertEqual(it1["opportunity_id"], "op_active")
            self.assertEqual(it1["stage"], "needs_I")
            self.assertNotIn("q_baseline", it1)
            self.assertNotIn("source_bucket", it1)

            # After I -> needs_reveal_q, still NO q_baseline
            be.record_first_judgment(
                root, opportunity_id="op_active", request_id="ia", action="veto",
                thesis="t", counterevidence="c", falsifier="f", evaluated_at=now_s,
            )
            lp2 = be.list_pending_opportunities(root, as_of_now=now_s)
            self.assertEqual(lp2["items"][0]["stage"], "needs_reveal_q")
            self.assertNotIn("q_baseline", lp2["items"][0])
            self.assertIn("first_judgment", lp2["items"][0])

            # After reveal_q -> needs_H, q_baseline now visible
            be.reveal_q_baseline(
                root, opportunity_id="op_active", request_id="rqa", evaluated_at=now_s,
            )
            lp3 = be.list_pending_opportunities(root, as_of_now=now_s)
            self.assertEqual(lp3["items"][0]["stage"], "needs_H")
            self.assertEqual(lp3["items"][0]["q_baseline"]["action"], "include")

            # After H -> active_count == 0
            be.reveal_and_record_comparison(
                root, opportunity_id="op_active", request_id="ha", branch="H",
                action="veto", thesis="done", evaluated_at=now_s,
            )
            lp4 = be.list_pending_opportunities(root, as_of_now=now_s)
            self.assertEqual(lp4["active_count"], 0)


if __name__ == "__main__":
    unittest.main()
