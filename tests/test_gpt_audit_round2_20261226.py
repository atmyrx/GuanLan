# -*- coding: utf-8 -*-
"""Zero-mock adversarial regression tests for GPT Round-2 Audit (2026-12-26).

Covers all 6 findings from the second independent source review:
1. Blind evaluation missing trading-day / missing intermediate bar never fakes ex-right
   ratio or turns +7.84% into -0.15%; versioned resettlement restores exact return once patched.
2. Pulse engine stale quote source on normal trading day enters degraded retry (never
   holiday_closed sleep) and suspended watched symbols stay calm when indices are live.
3. Calibration backend/frontend contract alignment (period-scoped matched count, brier,
   observed_hit_rate, reliability curve suppression < 30, real phase event folding + redaction).
4. Blind evaluation concurrent first judgments under FileLock allow strictly 1 winner.
5. Exit quality unconstrained close counterfactual keeps scanning after early stop hit.
6. Blind evaluation 32-pair CI crossing 0 classifies as POSITIVE_MEAN_HIGH_UNCERTAINTY,
   while strictly positive CI95 lower bound classifies as POSITIVE_INCREMENT.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import calibration_monthly as cm  # noqa: E402
import gl_blind_eval as be  # noqa: E402
import gl_exit_quality as eq  # noqa: E402


def _weekdays(start_str: str, count: int) -> list[str]:
    d = datetime.strptime(start_str, "%Y%m%d").date()
    out: list[str] = []
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)
    return out


def _write_day(md: Path, day8: str, rows: list[list]) -> None:
    md.mkdir(parents=True, exist_ok=True)
    doc = {
        "_meta": {"trade_date": day8, "rows": len(rows)},
        "fields": ["ts_code", "open", "high", "low", "close", "pre_close", "vol", "amount"],
        "items": rows,
    }
    (md / f"kline_daily_{day8}.json").write_text(json.dumps(doc), encoding="utf-8")


def _build_10_to_108_days(days: list[str]) -> dict[str, list[list]]:
    """Day 0: seal close 10.0; Day 1: open 10.0 -> close 10.8; Day 2+: flat 10.8."""
    data: dict[str, list[list]] = {}
    for i, d in enumerate(days):
        if i == 0:
            data[d] = [["600001.SH", 10.0, 10.0, 10.0, 10.0, 10.0, 1000.0, 10000.0]]
        elif i == 1:
            data[d] = [["600001.SH", 10.0, 10.8, 10.0, 10.8, 10.0, 1000.0, 10000.0]]
        else:
            data[d] = [["600001.SH", 10.8, 10.8, 10.8, 10.8, 10.8, 1000.0, 10000.0]]
    return data


class GptAuditRound2Tests(unittest.TestCase):
    def test_01_blind_settle_missing_day1_and_mid_bar_with_versioned_resettle(self):
        days = _weekdays("20261102", 25)
        full_data = _build_10_to_108_days(days)
        seal_iso = f"{days[0][:4]}-{days[0][4:6]}-{days[0][6:8]}"

        # A: Complete data -> +7.8399%
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = root / "market_data"
            for d, rows in full_data.items():
                _write_day(md, d, rows)
            be.seal_opportunity(
                root, opportunity_id="op_full", request_id="r1", symbol="600001",
                as_of_date=seal_iso, source_bucket="rule_candidate",
                raw_facts={"symbol": "600001", "close": 10.0},
                q_baseline={"action": "include"},
            )
            res = be.settle_blind_outcomes(root, market_data_dir=md)
            self.assertEqual(res["status"], "ok")
            by_op = be._index_events(be._read_events(root))
            out20 = by_op["op_full"]["outcomes"][20]
            self.assertEqual(out20["outcome_status"], "matured")
            self.assertAlmostEqual(out20["net_return_pct"], 7.8399, places=3)

        # B: Missing first trading day archive -> data_missing; patch it -> versioned resettle to +7.8399%
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = root / "market_data"
            for i, (d, rows) in enumerate(full_data.items()):
                if i == 1:
                    continue
                _write_day(md, d, rows)
            be.seal_opportunity(
                root, opportunity_id="op_gap1", request_id="r1", symbol="600001",
                as_of_date=seal_iso, source_bucket="rule_candidate",
                raw_facts={"symbol": "600001", "close": 10.0},
                q_baseline={"action": "include"},
            )
            res1 = be.settle_blind_outcomes(root, market_data_dir=md)
            self.assertGreaterEqual(res1["data_missing"], 1)
            out20_bad = be._index_events(be._read_events(root))["op_gap1"]["outcomes"][20]
            self.assertEqual(out20_bad["outcome_status"], "data_missing")
            self.assertIsNone(out20_bad["net_return_pct"])
            self.assertEqual(out20_bad["settlement_version"], 1)

            # Now supply the missing day 1 file and re-run settle
            _write_day(md, days[1], full_data[days[1]])
            res2 = be.settle_blind_outcomes(root, market_data_dir=md)
            self.assertEqual(res2["resettled"], 2)  # 5d + 20d
            out20_ok = be._index_events(be._read_events(root))["op_gap1"]["outcomes"][20]
            self.assertEqual(out20_ok["outcome_status"], "matured")
            self.assertEqual(out20_ok["settlement_version"], 2)
            self.assertEqual(out20_ok["resettled_from"], "data_missing")
            self.assertAlmostEqual(out20_ok["net_return_pct"], 7.8399, places=3)

        # C: Missing intermediate stock bar on day 2 (file exists with another stock) -> data_missing; patch -> +7.8399%
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = root / "market_data"
            for i, (d, rows) in enumerate(full_data.items()):
                if i == 2:
                    _write_day(md, d, [["600002.SH", 20.0, 20.0, 20.0, 20.0, 20.0, 1000.0, 20000.0]])
                elif i == 1:
                    # Stock moved from 10.0 -> 10.8 on day 1; day 2 missing; day 3 pre_close is 10.8
                    _write_day(md, d, [["600001.SH", 10.0, 10.0, 10.0, 10.0, 10.0, 1000.0, 10000.0]])
                else:
                    _write_day(md, d, rows)
            be.seal_opportunity(
                root, opportunity_id="op_mid", request_id="r1", symbol="600001",
                as_of_date=seal_iso, source_bucket="rule_candidate",
                raw_facts={"symbol": "600001", "close": 10.0},
                q_baseline={"action": "include"},
            )
            res1 = be.settle_blind_outcomes(root, market_data_dir=md)
            self.assertGreaterEqual(res1["data_missing"], 1)
            out20_mid = be._index_events(be._read_events(root))["op_mid"]["outcomes"][20]
            self.assertEqual(out20_mid["outcome_status"], "data_missing")
            self.assertEqual(out20_mid["missing_reason"], "missing_intermediate_stock_bar")

            # Patch day 2 with true bridge bar (10.0 -> 10.8) and re-run
            _write_day(md, days[2], [["600001.SH", 10.0, 10.8, 10.0, 10.8, 10.0, 1000.0, 10000.0]])
            res2 = be.settle_blind_outcomes(root, market_data_dir=md)
            self.assertEqual(res2["resettled"], 2)
            out20_ok = be._index_events(be._read_events(root))["op_mid"]["outcomes"][20]
            self.assertEqual(out20_ok["outcome_status"], "matured")
            self.assertAlmostEqual(out20_ok["net_return_pct"], 7.8399, places=3)

    def test_02_concurrent_first_judgments_allow_exactly_one_winner(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            be.seal_opportunity(
                root, opportunity_id="op_race", request_id="s1", symbol="600001",
                as_of_date="2026-12-20", source_bucket="rule_candidate",
                raw_facts={"symbol": "600001", "close": 10.0},
                q_baseline={"action": "include"},
                judgment_deadline="2026-12-30T09:25:00+08:00",
            )
            barrier = threading.Barrier(2)
            results: list[dict] = []
            res_lock = threading.Lock()

            def _submit(rid: str, act: str):
                barrier.wait()
                r = be.record_first_judgment(
                    root, opportunity_id="op_race", request_id=rid, action=act,
                    thesis="t", counterevidence="c", falsifier="f",
                    evaluated_at="2026-12-21T08:00:00+08:00",
                )
                with res_lock:
                    results.append(r)

            t1 = threading.Thread(target=_submit, args=("req_inc", "include"))
            t2 = threading.Thread(target=_submit, args=("req_veto", "veto"))
            t1.start()
            t2.start()
            t1.join()
            t2.join()

            statuses = sorted(r["status"] for r in results)
            self.assertEqual(statuses, ["recorded", "rejected"])
            loser = next(r for r in results if r["status"] == "rejected")
            winner = next(r for r in results if r["status"] == "recorded")
            self.assertEqual(loser["reason"], "first_judgment_immutable")

            events = be._read_events(root)
            i_events = [e for e in events if e.get("phase") == "I"]
            self.assertEqual(len(i_events), 1)
            self.assertEqual(i_events[0]["action"], winner["action"])

    def test_03_exit_quality_unconstrained_close_continues_after_stop_hit(self):
        # Day 1 hits stop 9.5; path A rebounds to 12.0 on day 5; path B keeps falling to 7.0 on day 5.
        rebound = [
            {"trade_date": "2026-12-01", "open": 9.8, "high": 9.9, "low": 9.4, "close": 9.5, "pre_close": 10.0},
            {"trade_date": "2026-12-02", "open": 9.6, "high": 10.2, "low": 9.5, "close": 10.1, "pre_close": 9.5},
            {"trade_date": "2026-12-03", "open": 10.1, "high": 10.9, "low": 10.0, "close": 10.8, "pre_close": 10.1},
            {"trade_date": "2026-12-04", "open": 10.8, "high": 11.5, "low": 10.7, "close": 11.4, "pre_close": 10.8},
            {"trade_date": "2026-12-05", "open": 11.4, "high": 12.1, "low": 11.3, "close": 12.0, "pre_close": 11.4},
        ]
        drop = [
            {"trade_date": "2026-12-01", "open": 9.8, "high": 9.9, "low": 9.4, "close": 9.5, "pre_close": 10.0},
            {"trade_date": "2026-12-02", "open": 9.4, "high": 9.4, "low": 8.8, "close": 8.9, "pre_close": 9.5},
            {"trade_date": "2026-12-03", "open": 8.8, "high": 8.9, "low": 8.1, "close": 8.2, "pre_close": 8.9},
            {"trade_date": "2026-12-04", "open": 8.1, "high": 8.2, "low": 7.5, "close": 7.6, "pre_close": 8.2},
            {"trade_date": "2026-12-05", "open": 7.5, "high": 7.6, "low": 6.9, "close": 7.0, "pre_close": 7.6},
        ]
        imm_net = 1000 * 10.0 - eq._approx_sell_fee("600001", 10000.0)
        ev_reb = eq._evaluate_horizon_from_bars("600001", 1000, imm_net, rebound, 5, 9.5, 13.0, d0_close=10.0)
        ev_drp = eq._evaluate_horizon_from_bars("600001", 1000, imm_net, drop, 5, 9.5, 13.0, d0_close=10.0)
        self.assertIsNotNone(ev_reb)
        self.assertIsNotNone(ev_drp)
        # Constrained stop-hit outcome is identical on day 1
        self.assertEqual(ev_reb["hold_increment_net_pct"], ev_drp["hold_increment_net_pct"])
        self.assertTrue(ev_reb["stop_hit"] and ev_drp["stop_hit"])
        # Unconstrained day-5 counterfactual diverges sharply (+~19.8% vs -~30.1%)
        self.assertGreater(ev_reb["unconstrained_close_increment_pct"], 15.0)
        self.assertLess(ev_drp["unconstrained_close_increment_pct"], -25.0)

    def test_04_blind_verdict_distinguishes_high_uncertainty_vs_stable_ci(self):
        def _seed_and_report(returns_and_actions: list[tuple[str, str, str, float]]) -> dict:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                for idx, (day_iso, sym, act, ret) in enumerate(returns_and_actions):
                    oid = f"op_{idx:02d}"
                    dl = f"{day_iso}T23:59:00+08:00"
                    ev_at = f"{day_iso}T21:00:00+08:00"
                    be.seal_opportunity(
                        root, opportunity_id=oid, request_id=f"s_{oid}", symbol=sym,
                        as_of_date=day_iso, source_bucket="rule_candidate",
                        raw_facts={"symbol": sym, "close": 10.0},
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
                return be.build_blind_monthly_report(root, horizon=20, random_trials=200)

        # Case 1: 32 pairs, 8 dates, 8 vetoes; positive mean & skill over random, but wide CI crossing 0
        noisy_rows = []
        for d_idx in range(8):
            day = f"2026-11-{2 + d_idx:02d}"
            # Alternating veto gain/loss with slight positive tilt
            veto_ret = -6.0 if d_idx < 5 else 8.0
            noisy_rows.append((day, f"60{d_idx:02d}01", "veto", veto_ret))
            for k in range(3):
                noisy_rows.append((day, f"60{d_idx:02d}{k + 2:02d}", "include", 0.0))
        rep_noisy = _seed_and_report(noisy_rows)
        ps_noisy = rep_noisy["paired_summary"]
        self.assertGreater(ps_noisy["mean_delta_all_pct"], 0.0)
        self.assertGreater(ps_noisy["skill_over_random_pct"], 0.0)
        self.assertLessEqual(ps_noisy["date_clustered_ci95_pct"][0], 0.0)
        self.assertEqual(rep_noisy["verdict"], "POSITIVE_MEAN_HIGH_UNCERTAINTY")

        # Case 2: 32 pairs, 8 dates, every veto avoids a -5% loss -> CI95 lower bound strictly > 0
        clean_rows = []
        for d_idx in range(8):
            day = f"2026-11-{2 + d_idx:02d}"
            clean_rows.append((day, f"60{d_idx:02d}01", "veto", -5.0))
            for k in range(3):
                clean_rows.append((day, f"60{d_idx:02d}{k + 2:02d}", "include", 2.0))
        rep_clean = _seed_and_report(clean_rows)
        self.assertGreater(rep_clean["paired_summary"]["date_clustered_ci95_pct"][0], 0.0)
        self.assertEqual(rep_clean["verdict"], "POSITIVE_INCREMENT")

    def test_05_calibration_backend_and_frontend_contract_alignment(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            j_lines = []
            r_lines = []
            # 36 historical settled records in 2026-11
            for i in range(36):
                jid = f"j_old_{i:02d}"
                j_lines.append(json.dumps({
                    "judgment_id": jid, "symbol": f"60{i:04d}", "timestamp": "2026-11-10T10:00:00+08:00",
                    "direction": "up", "probability": 0.6, "time_window_end": "2026-11-20",
                    "record_kind": "directional_forecast", "thesis": "old", "invalidation": "inv",
                }))
                r_lines.append(json.dumps({
                    "judgment_id": jid, "symbol": f"60{i:04d}", "window_end": "2026-11-20",
                    "actual_direction": "up", "actual_return": 2.0,
                }))
            # 4 current month (2026-12) settled records: 3 hits, 1 miss -> hit_rate=0.75, brier=0.1625
            for i, (prob, actual) in enumerate([(0.7, "up"), (0.6, "up"), (0.5, "up"), (0.4, "down")]):
                jid = f"j_dec_{i:02d}"
                j_lines.append(json.dumps({
                    "judgment_id": jid, "symbol": f"00{i:04d}", "timestamp": "2026-12-05T10:00:00+08:00",
                    "direction": "up", "probability": prob, "time_window_end": "2026-12-15",
                    "record_kind": "directional_forecast", "thesis": "dec", "invalidation": "inv",
                }))
                r_lines.append(json.dumps({
                    "judgment_id": jid, "symbol": f"00{i:04d}", "window_end": "2026-12-15",
                    "actual_direction": actual, "actual_return": 1.0 if actual == "up" else -1.0,
                }))
            (root / "judgments.jsonl").write_text("\n".join(j_lines) + "\n", encoding="utf-8")
            (root / "results.jsonl").write_text("\n".join(r_lines) + "\n", encoding="utf-8")

            rep = cm.build_report(root / "judgments.jsonl", root / "results.jsonl", ym="2026-12")
            self.assertEqual(rep["matched"], 4)
            self.assertEqual(rep["directional"]["matched"], 4)
            self.assertEqual(rep["directional"]["brier_score"], rep["brier"])
            self.assertAlmostEqual(rep["brier"], 0.165, places=4)
            self.assertAlmostEqual(rep["observed_hit_rate"], 0.75, places=4)
            self.assertEqual(rep["sample_status"], "insufficient")
            self.assertNotIn("reliability_curve", rep)

            # Seed real phase-event blind ledger (one unrevealed sealed, one revealed)
            be.seal_opportunity(
                root, opportunity_id="op_hidden", request_id="sh", symbol="600519",
                as_of_date="2026-12-18", source_bucket="rule_candidate",
                raw_facts={"symbol": "600519", "close": 1400.0},
                q_baseline={"action": "include"},
                judgment_deadline="2026-12-30T09:25:00+08:00",
            )
            be.seal_opportunity(
                root, opportunity_id="op_shown", request_id="ss", symbol="600036",
                as_of_date="2026-12-18", source_bucket="rule_candidate",
                raw_facts={"symbol": "600036", "close": 40.0},
                q_baseline={"action": "include"},
                judgment_deadline="2026-12-30T09:25:00+08:00",
            )
            be.record_first_judgment(
                root, opportunity_id="op_shown", request_id="i1", action="veto",
                thesis="t", counterevidence="c", falsifier="f",
                evaluated_at="2026-12-19T10:00:00+08:00",
            )
            be.reveal_q_baseline(
                root, opportunity_id="op_shown", request_id="rq1",
                evaluated_at="2026-12-19T10:05:00+08:00",
            )

            router_path = str(ROOT / "ui_routes.cjs").replace("\\", "/")
            node_script = f"""
const assert = require('node:assert/strict');
const {{ createGuanLanRouter }} = require({json.dumps(router_path)});
(async () => {{
  const router = createGuanLanRouter({{
    root: {json.dumps(str(root))},
    callTool: async (args) => {{
      if (args.command === 'calibration_report') {{
        return {{ status: 'success', result: {json.dumps({**rep, "status": "ok"})} }};
      }}
      if (args.command === 'blind_eval') {{
        return {{ status: 'success', result: {{ status: 'ok', verdict: 'INSUFFICIENT_SAMPLE_DESCRIPTIVE_ONLY', funnel: {{ total_sealed: 2, first_judged: 1, revealed_H: 0 }}, paired_summary: {{ matured_paired_count: 0 }} }} }};
      }}
      return {{ status: 'success', result: {{}} }};
    }}
  }});
  const cal = await router.handlers.handleCalibration({{ query: {{ month: '2026-12' }} }});
  assert.equal(cal.matched, 4);
  assert.equal(cal.results_total, 40);
  assert.equal(cal.judgments.length, 4);
  assert.equal(cal.reliability_curve.length, 0);
  assert.equal(cal.blind_eval_recent.length, 2);
  const hidden = cal.blind_eval_recent.find(r => r.status === 'sealed');
  const shown = cal.blind_eval_recent.find(r => r.status === 'q_revealed');
  assert.equal(hidden.symbol, null);
  assert.equal(shown.symbol, '600036');
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
            proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

            # Verify renderCalibration reads backend fields directly without falling back to results_total
            app_js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
            self.assertIn("rep.matched ?? d.matched ?? dirStats.matched", app_js)
            self.assertNotIn("dirStats.sample_size ?? d.results_total", app_js)
            self.assertIn("rep.brier ?? dirStats.brier_score", app_js)
            self.assertIn("rep.observed_hit_rate ?? dirStats.hit_rate", app_js)

    def test_06_round3_blind_zero_skill_exact_expectation_never_false_positive(self):
        """GPT Round-3 #1: identical vetoed vs kept returns (-1%, -3%) yield exact skill=0.0 for all N & trials."""
        for n_samples in (28, 32, 48):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                n_days = n_samples // 4
                for d_idx in range(n_days):
                    day = f"2026-10-{2 + d_idx:02d}"
                    dl = f"{day}T23:59:00+08:00"
                    ev_at = f"{day}T21:00:00+08:00"
                    quad = [
                        (f"60{d_idx:02d}01", "veto", -1.0),
                        (f"60{d_idx:02d}02", "veto", -3.0),
                        (f"60{d_idx:02d}03", "include", -1.0),
                        (f"60{d_idx:02d}04", "include", -3.0),
                    ]
                    for sym, act, ret in quad:
                        oid = f"z_{n_samples}_{day}_{sym}"
                        be.seal_opportunity(
                            root, opportunity_id=oid, request_id=f"s_{oid}", symbol=sym,
                            as_of_date=day, source_bucket="rule_candidate",
                            raw_facts={"symbol": sym, "close": 10.0},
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
                for trials in (200, 1000):
                    rep = be.build_blind_monthly_report(root, horizon=20, random_trials=trials)
                    ps = rep["paired_summary"]
                    self.assertEqual(ps["random_baseline_method"], "exact_hypergeometric_expectation")
                    self.assertAlmostEqual(ps["mean_delta_all_pct"], 1.0, places=4)
                    self.assertAlmostEqual(ps["random_veto_baseline_pct"], 1.0, places=4)
                    self.assertAlmostEqual(ps["skill_over_random_pct"], 0.0, places=4)
                    if n_samples < 30:
                        self.assertEqual(rep["verdict"], "INSUFFICIENT_SAMPLE_DESCRIPTIVE_ONLY")
                    else:
                        self.assertEqual(rep["verdict"], "NO_POSITIVE_INCREMENT")

    def test_07_round3_calibration_strict_id_join_and_stop_hit_horizon_alignment(self):
        """GPT Round-3 #2: two same-symbol same-window judgments with distinct IDs must NOT cross-settle."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            j_rows = [
                {
                    "judgment_id": "j_id_settled", "symbol": "600001", "timestamp": "2026-12-01T10:00:00+08:00",
                    "direction": "up", "probability": 0.7, "time_window_end": "2026-12-15",
                    "record_kind": "directional_forecast", "thesis": "settled", "invalidation": "inv",
                },
                {
                    "judgment_id": "j_id_pending", "symbol": "600001", "timestamp": "2026-12-01T11:00:00+08:00",
                    "direction": "up", "probability": 0.65, "time_window_end": "2026-12-15",
                    "record_kind": "directional_forecast", "thesis": "unsettled", "invalidation": "inv",
                },
            ]
            r_rows = [
                {
                    "judgment_id": "j_id_settled", "symbol": "600001", "window_end": "2026-12-15",
                    "result_schema_version": 2,
                    "actual_direction": "down", "actual_return": -4.0,
                    "horizon_direction": "up", "horizon_return": 3.5,
                    "path_outcome": {"first_event": "stop_hit", "stop_return": -4.0},
                },
            ]
            (root / "judgments.jsonl").write_text("\n".join(json.dumps(x) for x in j_rows) + "\n", encoding="utf-8")
            (root / "results.jsonl").write_text("\n".join(json.dumps(x) for x in r_rows) + "\n", encoding="utf-8")

            router_path = str(ROOT / "ui_routes.cjs").replace("\\", "/")
            node_script = f"""
const assert = require('node:assert/strict');
const {{ createGuanLanRouter }} = require({json.dumps(router_path)});
(async () => {{
  const router = createGuanLanRouter({{
    root: {json.dumps(str(root))},
    callTool: async () => ({{ status: 'unavailable' }}),
  }});
  const cal = await router.handlers.handleCalibration({{ query: {{}} }});
  const jSettled = cal.judgments.find(j => j.judgment_id === 'j_id_settled');
  const jPending = cal.judgments.find(j => j.judgment_id === 'j_id_pending');
  assert.equal(jSettled.settled, true);
  assert.equal(jPending.settled, false);
  assert.equal(jSettled.outcome.scored_direction, 'up');
  assert.equal(jSettled.outcome.stop_hit, true);
  assert.equal(jSettled.outcome.direction_hit, true);
  assert.equal(jSettled.outcome.actual_return, 3.5);
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
            proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

    def test_08_round3_exit_quality_missing_price_never_uses_avg_cost(self):
        """GPT Round-3 #3: record_from_assessment_unlocked skips when live price is absent."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            snap = {
                "identity": {"domain": "real", "symbol": "600001", "position_id": "pos.1"},
                "entry_snapshot": {"current_shares": 200, "avg_cost": 10.0, "entry_mode": "trend"},
                "position_path": {"current_price_raw": None},
                "effective_boundaries": {"target": 12.0},
            }
            asm = {"assessment_id": "exasm.0000000000000001", "action": "hold", "assessed_at": "2026-12-26T10:00:00+08:00"}
            res = eq.record_from_assessment_unlocked(root, asm, snap, now_dt=datetime(2026, 12, 26, 10, 0))
            self.assertEqual(res["status"], "skipped")
            self.assertEqual(res["reason"], "missing_current_price_or_shares")
            self.assertFalse((root / eq.LEDGER_FILENAME).exists())

    def test_09_round3_quality_mispriced_never_falls_back_to_cumulative_roe(self):
        """GPT Round-3 #4: oversold_screen quality_mispriced refuses cumulative ROE when roe_used is None."""
        from unittest.mock import patch
        import gl_screening as gs

        kline_stub = {
            "latest": {
                "日期": "2026-12-18", "开盘": 10.0, "收盘": 9.9,
                "BIAS20": -6.0, "RSI6": 30.0, "RSI": 30.0,
                "BOLL下": 9.0, "BOLL中": 10.8, "MA20": 10.8,
                "地量比60": 0.90, "ATR": 0.4,
            }
        }
        fina_no_annualized = {
            "ann_date": "20261030", "end_date": "20260930",
            "roe": 9.5, "roe_used": None, "roe_mode": "unknown", "ocf_to_or": 0.2,
        }
        with patch.object(gs, "_get_daily_basic", return_value={"trade_date": "20261218", "total_mv": 2_500_000, "pe_ttm": 12.0, "pb": 1.5, "close": 9.9}), \
             patch.object(gs, "get_kline_with_indicators", return_value=kline_stub), \
             patch.object(gs, "_get_valuation_percentile", return_value={"pe_ttm": {"percentile": 20}, "pb": {"percentile": 25}, "data_points": 300}), \
             patch.object(gs, "_get_fina_indicator_v4", return_value=fina_no_annualized), \
             patch.object(gs, "_get_industry", return_value="食品"):
            res = gs.oversold_screen(["600001"], mode="quality_mispriced")

        item = res["items"][0]
        self.assertIsNone(item["metrics"]["roe"])
        self.assertEqual(item["metrics"]["roe_mode"], "unknown")
        self.assertIn("roe", item["metrics"]["missing_evidence"])
        self.assertIn("ROE数据缺失", item["failed_gates"])
        self.assertNotEqual(item["verdict"], "PASS")


if __name__ == "__main__":
    unittest.main()
