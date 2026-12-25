"""Red-team adversarial tests for GL-EXIT P0–P5 (`ADV-01..09`).

Intentionally attacks time locks, idempotency keys, optimistic concurrency,
rationale spam, input fuzzing, O(N) share-count DoS, negative slippage,
ex-right/gap-down/limit-down settlement, close-confirmed stops, and symlinks.
Runs strictly inside `tempfile.TemporaryDirectory()`. Zero side effects.
"""
from __future__ import annotations

import json
import math
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from filelock import FileLock

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from gl_exit_lifecycle import (
    build_position_lifecycle,
    exit_lifecycle_command,
    record_review_event,
    submit_exit_assessment,
)
from gl_exit_policy import evaluate_exit_paths, exit_evaluate_command
from gl_exit_quality import (
    build_quality_report,
    exit_quality_command,
    record_quality_decision,
    settle_quality_records,
)
from gl_swap_compare import compare_equal_cash_release, compare_swap
from sell_check_service import _norm_iso_date, _num_pos

_CHINA = timezone(timedelta(hours=8))


def _make_sqlite(root: Path, bars_by_ts: dict[str, list[tuple]]) -> None:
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
    conn.commit()
    conn.close()


def _write_real_fixture(root: Path, positions: list[dict], trades: list[dict]) -> None:
    (root / "positions.json").write_text(json.dumps({"positions": positions}, ensure_ascii=False), encoding="utf-8")
    (root / "trades.json").write_text(json.dumps(trades, ensure_ascii=False), encoding="utf-8")


class GlExitAdversarialTests(unittest.TestCase):
    def test_adv01_exit_quality_timelock_blocks_retroactive_and_future_cheating(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            # Already has future bars after 2026-12-01!
            _make_sqlite(root, {
                "600001.SH": [
                    ("20261201", 10.0, 10.2, 9.8, 10.0, 10.0, 1000, 10000),
                    ("20261202", 10.5, 11.0, 10.4, 10.9, 10.0, 2000, 20000),
                    ("20261203", 10.9, 11.2, 10.8, 11.0, 10.9, 2000, 20000),
                    ("20261204", 11.0, 11.3, 10.9, 11.2, 11.0, 2000, 20000),
                    ("20261205", 11.2, 11.5, 11.1, 11.4, 11.2, 2000, 20000),
                    ("20261208", 11.4, 11.6, 11.3, 11.5, 11.4, 2000, 20000),
                ]
            })
            now_dt = datetime(2026, 12, 10, 15, 0, tzinfo=_CHINA)

            # Future date rejected
            fut = record_quality_decision(root, lock, params={
                "request_id": "adv_fut", "symbol": "600001", "decision": "hold",
                "decision_date": "2026-12-20", "ref_price": 10.0, "shares": 100,
            }, now=now_dt)
            self.assertEqual(fut["status"], "rejected")
            self.assertEqual(fut["reason"], "future_decision_date_not_allowed")

            # Retroactive blind seal rejected outright
            retro_blind = exit_quality_command(root, lock, params={
                "action": "seal_blind", "request_id": "adv_rb", "symbol": "600001",
                "decision": "hold", "decision_date": "2026-12-01", "ref_price": 10.0, "shares": 100,
            }, now=now_dt)
            self.assertEqual(retro_blind["status"], "rejected")
            self.assertEqual(retro_blind["reason"], "retroactive_blind_seal_prohibited")

            # Retroactive normal record forced contaminated=True & excluded from skill report
            retro_rec = record_quality_decision(root, lock, params={
                "request_id": "adv_rr", "symbol": "600001", "decision": "hold",
                "decision_date": "2026-12-01", "ref_price": 10.0, "shares": 100,
            }, now=now_dt)
            self.assertEqual(retro_rec["status"], "ok")
            self.assertTrue(retro_rec["contaminated"])
            self.assertEqual(retro_rec["contamination_reason"], "retroactive_or_post_outcome_bars_present")

            settle_quality_records(root, lock, as_of_date="2026-12-10", now=now_dt)
            rep = build_quality_report(root, lock, horizon=5)
            self.assertEqual(rep["valid_settled_count"], 0)
            self.assertEqual(rep["contaminated_excluded_count"], 1)

    def test_adv02_idempotency_conflict_and_malformed_request_ids(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            _write_real_fixture(
                root,
                positions=[{"symbol": "600002", "name": "乙", "status": "active", "shares": 200, "cost": 10.0, "stop_loss": 9.0, "entry_date": "2026-12-01", "position_id": "pos.e2"}],
                trades=[{"symbol": "600002", "action": "buy", "price": 10.0, "shares": 200, "date": "2026-12-01", "position_id": "pos.e2"}],
            )
            now_dt = datetime(2026, 12, 10, 15, 0, tzinfo=_CHINA)

            # Invalid request_ids rejected
            for bad_id in ("", "bad id\nwith newline", "../escape", "a" * 130):
                res = record_review_event(root, lock, domain="real", symbol="600002", trigger_type="target", summary="x", request_id=bad_id, now=now_dt)
                self.assertEqual(res["status"], "rejected")

            # Same request_id with altered payload -> conflict!
            ok = record_review_event(root, lock, domain="real", symbol="600002", trigger_type="target", summary="x", step=2, request_id="ev.req.1", now=now_dt)
            self.assertEqual(ok["status"], "ok")
            conflict = record_review_event(root, lock, domain="real", symbol="600002", trigger_type="hard_stop", summary="tampered", step=2, request_id="ev.req.1", now=now_dt)
            self.assertEqual(conflict["status"], "conflict")
            self.assertEqual(conflict["reason"], "request_id_conflict")

            # Same quality request_id with altered decision -> conflict!
            q_ok = record_quality_decision(root, lock, params={
                "request_id": "q.req.1", "symbol": "600002", "decision": "hold",
                "decision_date": "2026-12-10", "ref_price": 10.0, "shares": 200,
            }, now=now_dt)
            self.assertEqual(q_ok["status"], "ok")
            q_conf = record_quality_decision(root, lock, params={
                "request_id": "q.req.1", "symbol": "600002", "decision": "exit_all",
                "decision_date": "2026-12-10", "ref_price": 10.0, "shares": 200,
            }, now=now_dt)
            self.assertEqual(q_conf["status"], "conflict")

    def test_adv03_missing_basis_digest_and_absurd_protection_stops_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            _write_real_fixture(
                root,
                positions=[{"symbol": "600003", "name": "丙", "status": "active", "shares": 300, "cost": 10.0, "stop_loss": 9.5, "target": 12.0, "entry_date": "2026-12-01", "position_id": "pos.e3"}],
                trades=[{"symbol": "600003", "action": "buy", "price": 10.0, "shares": 300, "date": "2026-12-01", "position_id": "pos.e3"}],
            )
            now_dt = datetime(2026, 12, 10, 15, 0, tzinfo=_CHINA)
            snap = build_position_lifecycle(root, lock, domain="real", symbol="600003", quote={"price": 10.5, "timestamp": "2026-12-10 14:50:00"}, now=now_dt)
            digest = snap["identity"]["basis_digest"]

            # Missing basis_digest MUST be rejected (no bypass!)
            no_dig = submit_exit_assessment(root, lock, domain="real", symbol="600003", params={
                "action": "hold", "request_id": "a.nodig", "quote": {"price": 10.5},
                "forward_thesis": "趋势多头且资金流入续持", "strongest_counter_evidence": "振幅扩大",
                "protection_stop": 9.8, "next_review_due": "2026-12-15",
            }, now=now_dt)
            self.assertEqual(no_dig["reason"], "basis_digest_required")

            # protection_stop >= current_price MUST be rejected
            hi_stop = submit_exit_assessment(root, lock, domain="real", symbol="600003", params={
                "action": "hold", "request_id": "a.histop", "basis_digest": digest, "quote": {"price": 10.5},
                "forward_thesis": "趋势多头且资金流入续持", "strongest_counter_evidence": "振幅扩大",
                "protection_stop": 10.8, "next_review_due": "2026-12-15",
            }, now=now_dt)
            self.assertEqual(hi_stop["reason"], "protection_stop_at_or_above_current_price")

            # protection_stop < effective hard_stop (9.5) MUST be rejected
            lo_stop = submit_exit_assessment(root, lock, domain="real", symbol="600003", params={
                "action": "hold", "request_id": "a.lostop", "basis_digest": digest, "quote": {"price": 10.5},
                "forward_thesis": "趋势多头且资金流入续持", "strongest_counter_evidence": "振幅扩大",
                "protection_stop": 9.0, "next_review_due": "2026-12-15",
            }, now=now_dt)
            self.assertEqual(lo_stop["reason"], "protection_stop_below_effective_hard_stop")

    def test_adv04_day1_day2_digit_churn_still_triggers_repeated_rationale_warning(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            _write_real_fixture(
                root,
                positions=[{"symbol": "600004", "name": "丁", "status": "active", "shares": 200, "cost": 10.0, "stop_loss": 9.5, "entry_date": "2026-12-01", "position_id": "pos.e4"}],
                trades=[{"symbol": "600004", "action": "buy", "price": 10.0, "shares": 200, "date": "2026-12-01", "position_id": "pos.e4"}],
            )
            now_dt = datetime(2026, 12, 10, 15, 0, tzinfo=_CHINA)
            snap = build_position_lifecycle(root, lock, domain="real", symbol="600004", quote={"price": 11.0}, now=now_dt)
            dig = snap["identity"]["basis_digest"]
            r1 = submit_exit_assessment(root, lock, domain="real", symbol="600004", params={
                "action": "hold", "request_id": "h.day1", "basis_digest": dig, "quote": {"price": 11.0},
                "forward_thesis": "板块强势且均线多头排列，暂继续持有观察",
                "strongest_counter_evidence": "短线振幅偏大",
                "protection_stop": 10.2, "next_review_due": "2026-12-15",
                "what_changed_since_prev": "继续观察第1天无明显变化",
            }, now=now_dt)
            self.assertEqual(r1["status"], "ok")
            r2 = submit_exit_assessment(root, lock, domain="real", symbol="600004", params={
                "action": "hold", "request_id": "h.day2", "basis_digest": dig, "quote": {"price": 11.0},
                "forward_thesis": "板块强势且均线多头排列，暂继续持有观察",
                "strongest_counter_evidence": "短线振幅偏大",
                "protection_stop": 10.2, "next_review_due": "2026-12-16",
                "what_changed_since_prev": "继续观察第2天无明显变化",
            }, now=now_dt)
            self.assertTrue(r2["repeated_rationale_warning"])

    def test_adv05_malformed_symbol_date_float_and_type_confusion_fuzzing(self):
        # sell_check_service strict date & finite number
        self.assertIsNone(_norm_iso_date("2026-99-99"))
        self.assertIsNone(_norm_iso_date("2026-02-30"))
        self.assertEqual(_norm_iso_date("2026-12-25 10:00:00"), "2026-12-25")
        self.assertFalse(_num_pos(math.inf))
        self.assertFalse(_num_pos(math.nan))
        self.assertFalse(_num_pos(True))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            for bad_sym in ("20261225", "../../600001", "600001;DROP", 600001, True):
                r = exit_lifecycle_command(root, lock, symbol=bad_sym if isinstance(bad_sym, str) else None, params={"action": "snapshot", "symbol": bad_sym})
                self.assertIn(r["status"], ("rejected", "not_found"))
            bad_step = exit_lifecycle_command(root, lock, symbol="600001", params={"action": "record_event", "step": "not_an_int"})
            self.assertEqual(bad_step["reason"], "invalid_numeric_param")
            bad_h = exit_quality_command(root, lock, params={"action": "report", "horizon_days": True})
            self.assertEqual(bad_h["reason"], "invalid_horizon_days")
            bad_pol_h = exit_evaluate_command(root, lock, params={"domain": "real", "horizon_days": True})
            self.assertEqual(bad_pol_h["reason"], "invalid_horizon_days")
            bad_dom = exit_evaluate_command(root, lock, params={"domain": "evil"})
            self.assertEqual(bad_dom["reason"], "invalid_domain")

        # no_trade_buffer_pct=0.0 MUST NOT be overwritten to 1.5!
        sw = compare_swap({"symbol": "600001", "price": 10.0, "shares": 500, "expected_return_pct": 1.0}, None, no_trade_buffer_pct=0.0)
        self.assertEqual(sw["status"], "success")
        self.assertEqual(sw["result"]["no_trade_buffer_pct"], 0.0)

    def test_adv06_huge_share_count_dos_and_extreme_slippage_blocked(self):
        t0 = time.perf_counter()
        res = compare_equal_cash_release([
            {"symbol": "600001", "price": 1.5, "shares": 100_000_000, "stop_loss": 1.4},
            {"symbol": "688001", "price": 12.0, "shares": 50_000_000, "stop_loss": 11.0},
        ], target_cash_cny=10_000_000.0)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(res["status"], "success")
        self.assertLess(elapsed_ms, 50.0, f"O(log N) expected <50ms, got {elapsed_ms:.1f}ms")
        self.assertEqual(res["result"]["feasible_count"], 2)

        # Extreme slippage (>=1000 bps or negative or NaN) MUST be rejected!
        for bad_slip in (50000, 1001, -10, math.nan, math.inf, True):
            r = compare_equal_cash_release([{"symbol": "600001", "price": 10.0, "shares": 500}], target_cash_cny=1000.0, slippage_bps=bad_slip)
            self.assertEqual(r["status"], "error")
            r2 = compare_swap({"symbol": "600001", "price": 10.0, "shares": 500}, None, slippage_bps=bad_slip)
            self.assertEqual(r2["status"], "error")

    def test_adv07_ex_right_gap_down_and_limit_down_settlement_realism(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            # 1) Ex-right 2-for-1 split in lifecycle keeps unrealized PnL near 0 (not -50%!)
            _write_real_fixture(
                root,
                positions=[{"symbol": "600010", "name": "送股", "status": "active", "shares": 300, "cost": 20.0, "stop_loss": 18.0, "entry_date": "2026-12-01", "position_id": "pos.sp"}],
                trades=[{"symbol": "600010", "action": "buy", "price": 20.0, "shares": 300, "date": "2026-12-01", "position_id": "pos.sp"}],
            )
            _make_sqlite(root, {
                "600010.SH": [
                    ("20261201", 20.0, 20.2, 19.8, 20.0, 20.0, 1000, 20000),
                    ("20261202", 10.0, 10.1, 9.9, 10.0, 10.0, 2000, 20000),
                ],
                # 2) Gap-down below stop (stop=9.5, opens at 8.8) -> MUST settle at worse 8.8, NOT 9.5!
                "600011.SH": [
                    ("20261201", 10.0, 10.0, 10.0, 10.0, 10.0, 1000, 10000),
                    ("20261202", 8.8, 9.6, 8.7, 9.0, 10.0, 2000, 18000),
                    ("20261203", 9.0, 9.1, 8.9, 9.0, 9.0, 1000, 9000),
                    ("20261204", 9.0, 9.1, 8.9, 9.0, 9.0, 1000, 9000),
                    ("20261205", 9.0, 9.1, 8.9, 9.0, 9.0, 1000, 9000),
                    ("20261208", 9.0, 9.1, 8.9, 9.0, 9.0, 1000, 9000),
                ],
                # 3) One-word limit-down (9.00) defers stop sell to next tradable open (8.50)!
                "600012.SH": [
                    ("20261201", 10.0, 10.0, 10.0, 10.0, 10.0, 1000, 10000),
                    ("20261202", 9.0, 9.0, 9.0, 9.0, 10.0, 100, 900),
                    ("20261203", 8.5, 8.8, 8.4, 8.7, 9.0, 2000, 17400),
                    ("20261204", 8.7, 8.9, 8.6, 8.8, 8.7, 1000, 8800),
                    ("20261205", 8.8, 8.9, 8.7, 8.8, 8.8, 1000, 8800),
                    ("20261208", 8.8, 8.9, 8.7, 8.8, 8.8, 1000, 8800),
                ],
            })
            snap = build_position_lifecycle(root, lock, domain="real", symbol="600010", now=datetime(2026, 12, 2, 15, 0, tzinfo=_CHINA))
            self.assertAlmostEqual(snap["position_path"]["current_cycle_net_pnl_cny"], 0.0, delta=25.0)
            self.assertLess(snap["position_path"]["total_profit_giveback_pct"], 5.0)

            # Record quality decisions BEFORE outcome (mocking empty future window date)
            t0_dt = datetime(2026, 12, 1, 14, 0, tzinfo=_CHINA)
            # Direct insert so we test settle_quality_records strictly against gap-down & limit-down bars
            ledger = root / "exit_quality_ledger.jsonl"
            for qid, sym in (("q.gap", "600011"), ("q.ld", "600012")):
                gross = 5000.0
                row = {
                    "record_type": "exit_quality_decision", "quality_id": qid, "request_id": qid,
                    "domain": "real", "symbol": sym, "decision": "hold", "decision_date": "2026-12-01",
                    "shares_at_decision": 500, "ref_price": 10.0, "immediate_exit_net_cny": 4992.45,
                    "protection_stop": 9.5, "target_price": 12.0, "contaminated": False,
                    "recorded_at": t0_dt.isoformat(timespec="seconds"),
                }
                with ledger.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row) + "\n")
            settle_quality_records(root, lock, as_of_date="2026-12-10")
            lines = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
            s_map = {r["quality_id"]: r for r in lines if r["record_type"] == "exit_quality_settlement"}
            # Gap-down filled at ~8.8 (-12%), NOT at 9.5 (-5%)!
            self.assertLess(s_map["q.gap"]["horizons"]["d5"]["hold_increment_net_pct"], -10.0)
            # One-word limit-down deferred to 8.5 (-15%)!
            self.assertTrue(s_map["q.ld"]["horizons"]["d5"]["deferred_limit_down"])
            self.assertLess(s_map["q.ld"]["horizons"]["d5"]["hold_increment_net_pct"], -13.0)

    def test_adv08_close_confirmation_stop_not_triggered_prematurely_intraday(self):
        lc = {
            "status": "ok",
            "identity": {"domain": "real", "symbol": "600020", "position_id": "pos.c"},
            "entry_snapshot": {"entry_mode": "trend", "current_shares": 200, "avg_cost": 10.0},
            "holding_trading_days": 5,
            "position_path": {
                "current_price_raw": 9.4, "mfe_pct": 1.0, "total_profit_giveback_pct": 0.0,
                "price_drawdown_from_peak_pct": 6.0, "current_return_pct": -6.0, "recent_bars": [],
            },
            "effective_boundaries": {"hard_stop": 9.5, "target": 12.0, "confirmation": "close"},
            "lot_and_t1": {"current_shares": 200, "sellable_shares_today": 200, "t_plus_1_locked": False},
        }
        q_intra = {"时间戳": "2026-12-25 10:30:00", "昨收": 9.8, "今开": 9.7, "最高": 9.8, "最低": 9.3, "最新价": 9.4}
        ev = evaluate_exit_paths(lc, quote=q_intra)
        self.assertFalse(ev["hard_discipline_override"])
        self.assertEqual(ev["primary_action"], "await_close_confirmation")
        self.assertEqual(ev["paths"]["path_1_hard_discipline"]["status"], "intraday_breach_pending_close")

        # Official daily close below stop MUST trigger hard override
        lc_closed = json.loads(json.dumps(lc))
        lc_closed["position_path"]["recent_bars"] = [{"trade_date": "2026-12-25", "open": 9.7, "high": 9.8, "low": 9.3, "close": 9.4, "pre_close": 9.8, "vol": 1000}]
        ev_c = evaluate_exit_paths(lc_closed)
        self.assertTrue(ev_c["hard_discipline_override"])
        self.assertEqual(ev_c["primary_action"], "exit_all")

    def test_adv09_symlink_ledger_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock = FileLock(str(root / "guanlan.lock"))
            _write_real_fixture(
                root,
                positions=[{"symbol": "600030", "name": "己", "status": "active", "shares": 100, "cost": 10.0, "stop_loss": 9.0, "entry_date": "2026-12-01", "position_id": "pos.sym"}],
                trades=[{"symbol": "600030", "action": "buy", "price": 10.0, "shares": 100, "date": "2026-12-01", "position_id": "pos.sym"}],
            )
            with mock.patch.object(Path, "is_symlink", return_value=True):
                r_lc = record_review_event(root, lock, domain="real", symbol="600030", trigger_type="target", summary="x")
                self.assertEqual(r_lc["status"], "rejected")
                self.assertEqual(r_lc["reason"], "symlink_ledger_refused")
                r_q = record_quality_decision(root, lock, params={
                    "request_id": "sym.q", "symbol": "600030", "decision": "hold",
                    "decision_date": datetime.now(_CHINA).date().isoformat(), "ref_price": 10.0, "shares": 100,
                })
                self.assertEqual(r_q["status"], "rejected")
                self.assertEqual(r_q["reason"], "symlink_ledger_refused")


if __name__ == "__main__":
    unittest.main()
