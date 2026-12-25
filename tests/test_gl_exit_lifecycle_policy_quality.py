"""Comprehensive isolated tests for GL-EXIT P0–P5 (`EXIT-T01..T32`).

Runs strictly inside `tempfile.TemporaryDirectory()` — ZERO mutation to live ledgers,
ZERO network access.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from filelock import FileLock

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from gl_exit_lifecycle import (
    build_position_lifecycle,
    exit_lifecycle_command,
    record_pulse_exit_event,
    record_review_event,
    submit_exit_assessment,
)
from gl_exit_policy import compute_candle_structure_features, evaluate_exit_paths
from gl_exit_quality import (
    build_quality_report,
    record_quality_decision,
    settle_quality_records,
)
from gl_swap_compare import compare_equal_cash_release, compare_swap
from sell_check_service import _build_target_crowding_review

_CHINA = timezone(timedelta(hours=8))


def _make_sqlite(root: Path, bars_by_ts: dict[str, list[tuple]], hs_rows: list[tuple] = ()) -> None:
    md = root / "market_data"
    md.mkdir(parents=True, exist_ok=True)
    db = md / "research_history_v1.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE daily (ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL, pre_close REAL, vol REAL, amount REAL)"
    )
    conn.execute("CREATE TABLE hs300_daily (trade_date TEXT, close REAL)")
    for ts, rows in bars_by_ts.items():
        for r in rows:
            conn.execute("INSERT INTO daily VALUES (?,?,?,?,?,?,?,?,?)", (ts, *r))
    for d, cl in hs_rows:
        conn.execute("INSERT INTO hs300_daily VALUES (?,?)", (d, cl))
    conn.commit()
    conn.close()


def _write_real_fixture(root: Path, positions: list[dict], trades: list[dict]) -> None:
    (root / "positions.json").write_text(json.dumps({"positions": positions}, ensure_ascii=False), encoding="utf-8")
    (root / "trades.json").write_text(json.dumps(trades, ensure_ascii=False), encoding="utf-8")


class GlExitSuiteTests(unittest.TestCase):
    def test_p0_cross_day_crowding_review_no_fake_calm_hold(self):
        # EXIT-T03: 12/25 Qingdao Port scenario — yesterday daily bar calm (amp ~2.08%),
        # today intraday quote wide swing (amp ~5.32%). MUST NOT return calm_trail_hold or fake vol_ratio!
        result = {
            "execution": {"reference_price": 11.05, "reference_observed_at": "2026-12-25T10:30:00+08:00"},
            "position": {"target": 11.19},
            "exit_plan": {"plan": {"target": 11.19}},
        }
        review = {
            "groups": {
                "recent_price_volume": {
                    "rows": [
                        {"trade_date": "2026-12-19", "close": 10.60, "high": 10.70, "low": 10.50, "vol": 1000},
                        {"trade_date": "2026-12-22", "close": 10.70, "high": 10.80, "low": 10.60, "vol": 1000},
                        {"trade_date": "2026-12-23", "close": 10.85, "high": 10.95, "low": 10.75, "vol": 1050},
                        {"trade_date": "2026-12-24", "close": 10.90, "high": 11.00, "low": 10.77, "vol": 1000},
                    ]
                },
                "fundamental_review": {"details": {"RSI6": 62.0}},
            }
        }
        quote = {"时间戳": "2026-12-25 10:30:00", "昨收": 10.90, "今开": 10.92, "最高": 11.35, "最低": 10.77, "最新价": 11.05}
        out = _build_target_crowding_review(result, review, quote=quote)
        self.assertNotEqual(out["status"], "calm_trail_hold")
        self.assertEqual(out["status"], "near_target_mixed")
        self.assertTrue(out["metrics"]["cross_date_lag"])
        self.assertFalse(out["metrics"]["time_aligned"])
        self.assertIsNone(out["metrics"]["vol_ratio"])
        self.assertGreater(out["metrics"]["intraday_amplitude_pct"], 5.0)

        # Mild intraday move with lagged daily bar -> near_target_unverified (still NOT calm_trail_hold!)
        mild_q = {"时间戳": "2026-12-25 10:30:00", "昨收": 10.90, "今开": 10.92, "最高": 11.10, "最低": 10.90, "最新价": 11.05}
        out_mild = _build_target_crowding_review(result, review, quote=mild_q)
        self.assertEqual(out_mild["status"], "near_target_unverified")

    def test_p1_rebuy_cycle_isolation_and_unknown_entry_mode(self):
        # EXIT-T02 & EXIT-T21
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            _write_real_fixture(
                root,
                positions=[
                    {"symbol": "600001", "name": "甲股", "status": "closed", "shares": 100, "cost": 10.0, "entry_date": "2026-11-01", "position_id": "pos.old"},
                    {"symbol": "600001", "name": "甲股", "status": "active", "shares": 200, "cost": 11.0, "stop_loss": 10.2, "target": 12.5, "entry_date": "2026-12-10", "position_id": "pos.new"},
                ],
                trades=[
                    {"symbol": "600001", "action": "buy", "price": 10.0, "shares": 100, "date": "2026-11-01", "position_id": "pos.old"},
                    {"symbol": "600001", "action": "sell", "price": 10.5, "shares": 100, "date": "2026-11-15", "position_id": "pos.old"},
                    {"symbol": "600001", "action": "buy", "price": 11.0, "shares": 200, "date": "2026-12-10", "position_id": "pos.new"},
                ],
            )
            # Write an open event scoped to old position_id directly in ledger
            (root / "exit_lifecycle.jsonl").write_text(
                json.dumps({
                    "record_type": "review_event", "event_id": "exevt.old", "request_id": "r_old",
                    "domain": "real", "symbol": "600001", "position_id": "pos.old",
                    "trigger_type": "target", "status": "open", "observed_at": "2026-11-10T10:00:00+08:00",
                }) + "\n",
                encoding="utf-8",
            )
            snap = build_position_lifecycle(root, lock, domain="real", symbol="600001", now=datetime(2026, 12, 20, 15, 0, tzinfo=_CHINA))
            self.assertEqual(snap["status"], "ok")
            self.assertEqual(snap["identity"]["position_id"], "pos.new")
            self.assertEqual(snap["open_events_count"], 0)
            self.assertEqual(snap["entry_snapshot"]["entry_mode"], "unknown")
            self.assertEqual(snap["entry_snapshot"]["entry_mode_source"], "missing")

    def test_p1_ex_right_no_fake_drawdown_and_day0_conservative_hwm(self):
        # EXIT-T07 & EXIT-T08
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            _write_real_fixture(
                root,
                positions=[{
                    "symbol": "600002", "name": "除权股", "status": "active",
                    "shares": 300, "cost": 20.0, "stop_loss": 18.0, "target": 24.0,
                    "entry_date": "2026-12-01", "position_id": "pos.ex1",
                }],
                trades=[{
                    "symbol": "600002", "action": "buy", "price": 20.0, "shares": 300,
                    "date": "2026-12-01", "executed_at": None, "position_id": "pos.ex1",
                }],
            )
            # Day 0 high=25.0 MUST be excluded because fill is date_only!
            # Day 2 splits 2-for-1: pre_close=10.0 vs prev close=20.0 -> adjusted stays flat, NO 50% fake drawdown!
            _make_sqlite(root, {
                "600002.SH": [
                    ("20261201", 20.0, 25.0, 19.5, 20.0, 20.0, 1000, 20000),
                    ("20261202", 20.0, 20.5, 19.8, 20.0, 20.0, 1000, 20000),
                    ("20261203", 10.0, 10.2, 9.9, 10.0, 10.0, 2000, 20000),
                ]
            }, hs_rows=[("20261201", 4000.0), ("20261203", 4040.0)])
            snap = build_position_lifecycle(root, lock, domain="real", symbol="600002", now=datetime(2026, 12, 3, 15, 0, tzinfo=_CHINA))
            pm = snap["position_path"]
            self.assertTrue(pm["entry_day_high_excluded"])
            self.assertTrue(pm["corporate_action_detected"])
            self.assertLess(pm["price_drawdown_from_peak_pct"], 5.0)
            self.assertAlmostEqual(pm["hs300_return_since_entry_pct"], 1.0, delta=0.1)

    def test_p1_continuation_constraints_needs_evidence_basis_digest_and_lot_limit(self):
        # EXIT-T06, T09, T10, T13, T22, T23
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            _write_real_fixture(
                root,
                positions=[{
                    "symbol": "601298", "name": "青岛港", "status": "active",
                    "shares": 100, "cost": 10.0, "stop_loss": 9.5, "target": 11.2,
                    "entry_date": "2026-12-01", "position_id": "pos.qdg",
                }],
                trades=[{
                    "symbol": "601298", "action": "buy", "price": 10.0, "shares": 100,
                    "date": "2026-12-01", "position_id": "pos.qdg",
                }],
            )
            now_dt = datetime(2026, 12, 20, 15, 0, tzinfo=_CHINA)
            snap = build_position_lifecycle(root, lock, domain="real", symbol="601298", now=now_dt)
            self.assertFalse(snap["lot_and_t1"]["can_partial_trim"])
            self.assertEqual(snap["lot_and_t1"]["trim_blocked_reason"], "single_lot_cannot_split")
            digest = snap["identity"]["basis_digest"]

            # Record open review event
            ev = record_pulse_exit_event(
                root, lock,
                event={"domain": "real", "symbol": "601298", "lockKey": "real|601298|target", "step": 2, "price": 11.2, "summary": "触及目标"},
                observed_at="2026-12-20T14:15:00+08:00", now=now_dt,
            )
            self.assertEqual(ev["status"], "ok")

            # Stale basis_digest rejected (EXIT-T23)
            bad_dig = submit_exit_assessment(root, lock, domain="real", symbol="601298", params={
                "action": "hold", "request_id": "a_bad_dig", "basis_digest": "0000000000000000",
                "forward_thesis": "趋势多头且资金流入续持", "strongest_counter_evidence": "振幅扩大",
                "protection_stop": 9.8, "next_review_due": "2026-12-28",
            }, now=now_dt)
            self.assertEqual(bad_dig["reason"], "stale_basis_digest")

            # Single-lot trim rejected (EXIT-T06)
            bad_trim = submit_exit_assessment(root, lock, domain="real", symbol="601298", params={
                "action": "trim", "request_id": "a_bad_trim", "basis_digest": digest,
            }, now=now_dt)
            self.assertEqual(bad_trim["reason"], "partial_trim_infeasible_for_lot_size")

            # Hold missing next_review_due or >15d rejected (EXIT-T09)
            bad_due = submit_exit_assessment(root, lock, domain="real", symbol="601298", params={
                "action": "hold", "request_id": "a_bad_due", "basis_digest": digest,
                "forward_thesis": "趋势多头且资金流入续持", "strongest_counter_evidence": "振幅扩大",
                "protection_stop": 9.8, "next_review_due": "2027-02-01",
            }, now=now_dt)
            self.assertEqual(bad_due["reason"], "invalid_or_unbounded_next_review_due")

            # needs_evidence keeps event OPEN (EXIT-T10/T13)
            ne = submit_exit_assessment(root, lock, domain="real", symbol="601298", params={
                "action": "needs_evidence", "request_id": "a_ne", "basis_digest": digest,
                "missing_evidence": "等待上交所临时股东会正式公告",
            }, now=now_dt)
            self.assertEqual(ne["status"], "ok")
            self.assertTrue(ne["events_kept_open"])
            snap_mid = build_position_lifecycle(root, lock, domain="real", symbol="601298", now=now_dt)
            self.assertEqual(snap_mid["open_events_count"], 1)

            # Valid first hold closes event
            h1 = submit_exit_assessment(root, lock, domain="real", symbol="601298", params={
                "action": "hold", "request_id": "a_h1", "basis_digest": digest,
                "forward_thesis": "交运板块RS靠前且突破前高，上移硬保护至10.61续持",
                "strongest_counter_evidence": "短期振幅放大至4.2%",
                "protection_stop": 9.8, "next_review_due": "2026-12-28",
            }, now=now_dt)
            self.assertEqual(h1["status"], "ok")
            self.assertIn(ev["event_id"], h1["events_closed"])

            # Idempotent replay returns exact same assessment_id
            h1_rep = submit_exit_assessment(root, lock, domain="real", symbol="601298", params={
                "action": "hold", "request_id": "a_h1", "basis_digest": digest,
                "forward_thesis": "交运板块RS靠前且突破前高，上移硬保护至10.61续持",
                "strongest_counter_evidence": "短期振幅放大至4.2%",
                "protection_stop": 9.8, "next_review_due": "2026-12-28",
            }, now=now_dt)
            self.assertTrue(h1_rep["idempotent_replay"])
            self.assertEqual(h1_rep["assessment_id"], h1["assessment_id"])

            # Second hold missing what_changed_since_prev rejected (EXIT-T22)
            h2_bad = submit_exit_assessment(root, lock, domain="real", symbol="601298", params={
                "action": "hold", "request_id": "a_h2_bad", "basis_digest": digest,
                "forward_thesis": "交运板块RS靠前且突破前高，上移硬保护至10.61续持",
                "strongest_counter_evidence": "短期振幅放大至4.2%",
                "protection_stop": 9.8, "next_review_due": "2026-12-29",
            }, now=now_dt)
            self.assertEqual(h2_bad["reason"], "missing_what_changed_since_prev")

            # Second hold with copy-pasted rationale flags repeated_rationale_warning
            h2_rep = submit_exit_assessment(root, lock, domain="real", symbol="601298", params={
                "action": "hold", "request_id": "a_h2_rep", "basis_digest": digest,
                "forward_thesis": "交运板块RS靠前且突破前高，上移硬保护至10.61续持",
                "strongest_counter_evidence": "短期振幅放大至4.2%",
                "protection_stop": 9.8, "next_review_due": "2026-12-29",
                "what_changed_since_prev": "继续观察没有变化",
            }, now=now_dt)
            self.assertTrue(h2_rep["repeated_rationale_warning"])

            # Past next_review_due auto-derives assessment_review_due event
            snap_due = build_position_lifecycle(root, lock, domain="real", symbol="601298", now=datetime(2026, 12, 29, 10, 0, tzinfo=_CHINA))
            self.assertTrue(snap_due["assessment_review_due"])

    def test_p2_swap_no_candidate_no_fake_zero_and_equal_cash_release(self):
        # EXIT-T11, T24, T29
        r_no_exp = compare_swap({"symbol": "600600", "price": 56.0, "shares": 100, "stop_loss": 54.0}, None)
        self.assertEqual(r_no_exp["status"], "success")
        res = r_no_exp["result"]
        self.assertEqual(res["expected_return_status"], "unprovided_breakeven_only")
        self.assertEqual(res["recommendation"], "BREAKEVEN_DIAGNOSTIC_ONLY")
        self.assertGreater(res["breakeven_hold_return_pct"], 0.0)
        self.assertFalse(res["paths"]["partial_trim_to_cash"]["feasible"])

        # Hard stop overrides even without candidate or expected_return
        r_hs = compare_swap({"symbol": "600600", "price": 53.5, "shares": 100, "hard_stop_triggered": True}, None)
        self.assertEqual(r_hs["result"]["recommendation"], "EXIT_CURRENT_FIRST")

        # Equal cash release filters out T+1 locked holding (EXIT-T29)
        eq = compare_equal_cash_release([
            {"symbol": "600001", "price": 10.0, "shares": 500, "stop_loss": 9.5, "t_plus_1_locked": True},
            {"symbol": "600002", "price": 20.0, "shares": 500, "stop_loss": 18.5},
        ], target_cash_cny=3000.0)
        self.assertEqual(eq["status"], "success")
        self.assertEqual(eq["result"]["feasible_count"], 1)
        self.assertEqual(eq["result"]["top_candidate_symbol"], "600002")

    def test_p2_exit_policy_hard_stop_override_t1_defer_and_conflicts(self):
        # EXIT-T04, T05, T12, T32
        base_lc = {
            "status": "ok",
            "identity": {"domain": "real", "symbol": "600003", "name": "丙股", "position_id": "pos.p"},
            "entry_snapshot": {"entry_mode": "trend", "current_shares": 100, "avg_cost": 10.0},
            "holding_trading_days": 22,
            "position_path": {
                "current_price_raw": 9.4, "mfe_pct": 12.0, "total_profit_giveback_pct": 60.0,
                "price_drawdown_from_peak_pct": 16.0, "current_return_pct": -6.0,
                "excess_return_vs_hs300_pct": -4.0, "giveback_applicable": True,
                "recent_bars": [{"trade_date": "2026-12-24", "open": 10.0, "high": 10.2, "low": 9.3, "close": 9.4, "pre_close": 10.0, "vol": 1000}],
            },
            "effective_boundaries": {"hard_stop": 9.5, "target": 11.5, "structure_price": 9.8, "confirmation": "intraday"},
            "lot_and_t1": {"current_shares": 100, "sellable_shares_today": 100, "t_plus_1_locked": False},
        }
        ev = evaluate_exit_paths(base_lc)
        self.assertTrue(ev["hard_discipline_override"])
        self.assertEqual(ev["primary_action"], "exit_all")
        self.assertEqual(ev["non_additive_max_trim_fraction"], 1.0)

        # T+1 locked defers execution
        locked_lc = json.loads(json.dumps(base_lc))
        locked_lc["lot_and_t1"].update({"sellable_shares_today": 0, "t_plus_1_locked": True})
        ev_lock = evaluate_exit_paths(locked_lc)
        self.assertFalse(ev_lock["executable_today"])
        self.assertEqual(ev_lock["primary_action"], "defer_next_executable_session")

        # Strong relative leader near target with wide reversal surfaces explicit conflict (EXIT-T12)
        conflict_lc = json.loads(json.dumps(base_lc))
        conflict_lc["position_path"].update({
            "current_price_raw": 11.4, "mfe_pct": 16.0, "current_return_pct": 14.0,
            "excess_return_vs_hs300_pct": 8.0, "total_profit_giveback_pct": 12.0, "price_drawdown_from_peak_pct": 2.0,
            "recent_bars": [{"trade_date": "2026-12-24", "open": 11.1, "high": 12.0, "low": 11.1, "close": 11.3, "pre_close": 11.1, "vol": 2000}],
        })
        ev_conf = evaluate_exit_paths(conflict_lc, restrictions={})
        self.assertGreaterEqual(len(ev_conf["conflicts"]), 1)

    def test_p4_exit_quality_ambiguity_blind_contamination_and_sample_gate(self):
        # EXIT-T25, T27, T28, T30
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            bars = [("20261201", 10.0, 10.2, 9.8, 10.0, 10.0, 1000, 10000)]
            # Day 2 touches BOTH stop (9.5) and target (11.0) -> ambiguous_same_day_stop_target!
            bars.append(("20261202", 10.0, 11.2, 9.4, 10.5, 10.0, 2000, 20000))
            for i in range(3, 25):
                bars.append((f"202612{i:02d}", 10.5, 10.7, 10.3, 10.5, 10.5, 1000, 10500))
            # Record live on 2026-12-01 BEFORE future bars exist (passes strict time lock!)
            t0 = datetime(2026, 12, 1, 14, 0, tzinfo=_CHINA)
            clean = record_quality_decision(root, lock, params={
                "request_id": "q_clean", "symbol": "600005", "decision": "hold",
                "decision_date": "2026-12-01", "ref_price": 10.0, "shares": 500,
                "protection_stop": 9.5, "target_price": 11.0,
            }, now=t0)
            self.assertFalse(clean["contaminated"])

            contam = record_quality_decision(root, lock, params={
                "request_id": "q_contam", "symbol": "600005", "decision": "hold",
                "decision_date": "2026-12-01", "ref_price": 10.0, "shares": 500,
                "blind_stage": "I", "q_revealed_before_i": True,
            }, now=t0)
            self.assertTrue(contam["contaminated"])

            # Now populate subsequent daily bars and settle
            _make_sqlite(root, {"600005.SH": bars})
            s_res = settle_quality_records(root, lock, as_of_date="2026-12-30")
            self.assertGreaterEqual(s_res["settled_now"], 1)
            self.assertGreaterEqual(s_res["ambiguous_same_day_detected"], 1)

            rep = build_quality_report(root, lock, horizon=20)
            self.assertEqual(rep["verdict"], "INSUFFICIENT_SAMPLE_DESCRIPTIVE_ONLY")
            self.assertEqual(rep["contaminated_excluded_count"], 1)
            self.assertEqual(rep["ambiguous_same_day_count"], 1)
            self.assertEqual(rep["valid_settled_count"], 1)
            # Conservative stop-first result MUST be negative vs 10.0 immediate exit
            self.assertLess(rep["hold_non_trade"]["mean_hold_increment_net_pct"], 0.0)


if __name__ == "__main__":
    unittest.main()
