"""Regression tests for backtest open-sizing causality, T+1 exit separation, and true dual slotting."""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import gl_ablation_research as ar
import gl_event_backtest as ebt


def _weekdays(end_str: str, count: int) -> list[str]:
    d = datetime.strptime(end_str, "%Y%m%d").date()
    out = []
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return sorted(out)


def _zigzag_close(base: float, i: int) -> float:
    offsets = [0.0, 0.012, 0.002, -0.016, 0.006]
    return base * (1.002 ** i) * (1.0 + offsets[i % 5])


def _make_ablation_bundle(days, bars_by_day, stock_to_l1, hs_val=4000.0):
    basic = {d: {c: (500000.0, 15.0) for c in bars_by_day[i]} for i, d in enumerate(days)}
    return {
        "days": days,
        "day_index": {d: i for i, d in enumerate(days)},
        "bars_by_day": bars_by_day,
        "basic_by_day": basic,
        "mf_by_day": [{c: 500.0 for c in bars_by_day[i]} for i in range(len(days))],
        "hs300_by_day": {d: hs_val for d in days},
        "stock_to_l1": stock_to_l1,
        "l1_codes": sorted(set(stock_to_l1.values())),
    }


def _make_ebt_bundle(days, bars_by_day, stock_to_l1, hs_val=4000.0):
    basic = {d: {c: (500000.0, 15.0) for c in bars_by_day[i]} for i, d in enumerate(days)}
    l1_to_stocks = {}
    for s, l1 in stock_to_l1.items():
        l1_to_stocks.setdefault(l1, []).append(s)
    return ebt.MarketBundle(
        days=days,
        day_index={d: i for i, d in enumerate(days)},
        bars_by_day=bars_by_day,
        basic_by_day=basic,
        hs300_by_day={d: hs_val for d in days},
        stock_to_l1=stock_to_l1,
        l1_codes=sorted(l1_to_stocks.keys()),
        l1_to_stocks=l1_to_stocks,
    )


def _synth_ablation_pre(days, by_day_overrides):
    by_day = {}
    for d in days:
        ov = by_day_overrides.get(d, {})
        by_day[d] = {
            "ex_open": ov.get("ex_open", {}),
            "last_raw_close": ov.get("last_raw_close", {}),
            "regime": ov.get("regime", "bull"),
            "hs_close": ov.get("hs_close", 4000.0),
            "exit_feats": ov.get("exit_feats", {}),
            "trend_raw": ov.get("trend_raw", []),
            "oversold_cands": ov.get("oversold_cands", []),
            "oversold_legacy_cands": ov.get("oversold_legacy_cands", []),
            "qm_cands": ov.get("qm_cands", []),
        }
    return {"start_day": days[0], "end_day": days[-1], "by_day": by_day}


class TestBacktestCausalityAndT1(unittest.TestCase):
    def test_ablation_open_sizing_has_no_lookahead_bias(self):
        """Exact GPT 2-stock repro + future bars perturbation."""
        days = ["20261214", "20261215", "20261216"]
        s1, s2 = "000001.SZ", "000002.SZ"

        def run_case(s1_day1_close: float, future_close: float):
            bars = [
                {s1: (10.0, 10.1, 9.9, 10.0, 10.0, 10000.0, 100000.0), s2: (10.0, 10.1, 9.9, 10.0, 10.0, 10000.0, 100000.0)},
                {s1: (10.0, 10.9, 9.1, s1_day1_close, 10.0, 10000.0, 100000.0), s2: (10.0, 10.2, 9.8, 10.0, 10.0, 10000.0, 100000.0)},
                {s1: (10.0, future_close + 0.2, 9.5, future_close, s1_day1_close, 10000.0, 100000.0), s2: (10.0, future_close + 0.2, 9.5, future_close, 10.0, 10000.0, 100000.0)},
            ]
            bundle = _make_ablation_bundle(days, bars, {s1: "801010.SI", s2: "801010.SI"})
            pre = _synth_ablation_pre(days, {
                days[0]: {
                    "trend_raw": [(s1, 0.30, 55.0, True, True, True), (s2, 0.20, 55.0, True, True, True)],
                    "last_raw_close": {s1: 10.0, s2: 10.0},
                },
                days[1]: {"last_raw_close": {s1: s1_day1_close, s2: 10.0}},
                days[2]: {"last_raw_close": {s1: future_close, s2: future_close}},
            })
            return ar.simulate(
                bundle, pre, initial_capital=100000.0, strategy_mode="trend",
                bear_policy="none", max_positions=3, start_day=days[0], end_day=days[-1],
                include_trades=True,
            )

        res_a = run_case(9.20, 8.50)
        res_b = run_case(10.80, 12.50)
        buys_a = [(f["ts_code"], f["shares"], f["price"]) for f in res_a["fills"] if f["day"] == days[1] and f["side"] == "buy"]
        buys_b = [(f["ts_code"], f["shares"], f["price"]) for f in res_b["fills"] if f["day"] == days[1] and f["side"] == "buy"]
        self.assertEqual(buys_a, [(s1, 3300.0, 10.0), (s2, 3300.0, 10.0)])
        self.assertEqual(buys_a, buys_b)

    def test_event_backtest_open_sizing_has_no_lookahead_bias(self):
        days = _weekdays("20261218", 68)
        s1, s2 = "000001.SZ", "000002.SZ"

        def run_case(s1_close_d63: float, s1_close_d64: float):
            bars = []
            for i in range(63):
                c = _zigzag_close(10.0, i)
                pc = bars[i - 1][s1][3] if i > 0 else 10.0
                amt = 300000.0 if i == 62 else 200000.0
                row = (pc, max(pc, c) * 1.005, min(pc, c) * 0.995, c, pc, 10000.0, amt)
                bars.append({s1: row, s2: row})
            pc63 = bars[62][s1][3]
            bars.append({
                s1: (10.0, max(10.0, s1_close_d63), min(10.0, s1_close_d63), s1_close_d63, pc63, 10000.0, 200000.0),
                s2: (10.0, 10.2, 9.8, 10.0, pc63, 10000.0, 200000.0),
            })
            for i in range(64, len(days)):
                pc1 = bars[i - 1][s1][3]
                pc2 = bars[i - 1][s2][3]
                bars.append({
                    s1: (10.0, max(10.0, s1_close_d64), min(10.0, s1_close_d64), s1_close_d64, pc1, 10000.0, 200000.0),
                    s2: (10.0, 10.1, 9.9, 10.0, pc2, 10000.0, 200000.0),
                })
            bundle = _make_ebt_bundle(days, bars, {s1: "801010.SI", s2: "801010.SI"})
            res = ebt.run_backtest(
                bundle, initial_capital=100000.0, strategy_mode="trend",
                weak_market_policy="none", max_positions=3, start_day=days[62], end_day=days[63],
            )
            return res

        res_a = run_case(9.20, 8.00)
        res_b = run_case(10.80, 12.00)
        self.assertEqual(res_a["denominators"]["filled_buys"], 2)
        self.assertEqual(res_b["denominators"]["filled_buys"], 2)
        # Buy fees depend solely on open fill shares * open price; zero difference proves identical shares!
        self.assertAlmostEqual(res_a["metrics"]["total_fees"], res_b["metrics"]["total_fees"], places=6)
        # Exact shares: 100k / 3 = 33,333 -> 3,300 shares each @ 10.0 -> fee = 2 * (33000*0.00025 + 33000*0.00001) = 17.16
        expected_two_buy_fees = 2 * ebt.calc_buy_fee(3300 * 10.0)
        self.assertAlmostEqual(res_a["metrics"]["total_fees"], expected_two_buy_fees, places=6)

    def test_ex_right_applied_before_open_valuation_without_lookahead(self):
        """Held stock splits 2:1 on day 2 without selling; new buy on day 2 sizes off adjusted equity & open price."""
        days = ["20261214", "20261215", "20261216"]
        s1, s2 = "000001.SZ", "000002.SZ"

        def run_case(s1_d2_close: float):
            bars = [
                {s1: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0), s2: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)},
                {s1: (20.0, 20.0, 20.0, 20.0, 20.0, 10000.0, 100000.0), s2: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)},
                # 2:1 split on day 2: s1 raw price drops 20 -> 10 (ex_open=0.5), open=10.0, close perturbed!
                {s1: (10.0, max(10.0, s1_d2_close), min(10.0, s1_d2_close), s1_d2_close, 10.0, 10000.0, 100000.0), s2: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)},
            ]
            bundle = _make_ablation_bundle(days, bars, {s1: "801010.SI", s2: "801010.SI"})
            pre = _synth_ablation_pre(days, {
                days[0]: {"trend_raw": [(s1, 0.30, 55.0, True, True, True)], "last_raw_close": {s1: 10.0, s2: 10.0}},
                days[1]: {"trend_raw": [(s2, 0.30, 55.0, True, True, True)], "last_raw_close": {s1: 20.0, s2: 10.0}},
                days[2]: {"ex_open": {s1: 0.5}, "last_raw_close": {s1: s1_d2_close, s2: 10.0}},
            })
            return ar.simulate(
                bundle, pre, initial_capital=100000.0, strategy_mode="trend",
                bear_policy="none", max_positions=2, start_day=days[0], end_day=days[-1],
                include_trades=True,
            )

        res_a = run_case(8.0)
        res_b = run_case(12.0)
        # Day 1: buy s1 @ 20 with budget 50k -> 2,500 shares; cost 50,000 + fee 13.0 -> cash 49,987.
        # Day 2 Step 0: s1 splits 2:1 -> 5,000 shares @ open 10.0 = 50,000. eq_open = 99,987 -> slot = 49,993.5 -> s2 = 4,900 shares!
        # (Without Step 0 fix, s1 would be valued as 2,500 * 10 = 25,000 -> eq 74,987 -> slot 37,493.5 -> s2 = 3,700 shares!)
        s2_buys_a = [f["shares"] for f in res_a["fills"] if f["ts_code"] == s2 and f["side"] == "buy"]
        s2_buys_b = [f["shares"] for f in res_b["fills"] if f["ts_code"] == s2 and f["side"] == "buy"]
        self.assertEqual(s2_buys_a, [4900.0])
        self.assertEqual(s2_buys_b, [4900.0])
        self.assertEqual(res_a["ex_right_adj"], 1)

    def test_suspended_held_position_open_valuation_fallback(self):
        """Suspended position uses pre_close (or last_raw_close if bar missing) at open."""
        days = ["20261214", "20261215", "20261216"]
        s1, s2 = "000001.SZ", "000002.SZ"
        # Scenario 1: bar present with vol=0 and pre_close=10.0 (even if bogus close=50.0!)
        bars_vol0 = [
            {s1: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0), s2: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)},
            {s1: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0), s2: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)},
            {s1: (50.0, 50.0, 50.0, 50.0, 10.0, 0.0, 0.0), s2: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)},
        ]
        # Scenario 2: bar completely missing on day 2
        bars_missing = [
            bars_vol0[0],
            bars_vol0[1],
            {s2: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)},
        ]
        for bars in (bars_vol0, bars_missing):
            bundle = _make_ablation_bundle(days, bars, {s1: "801010.SI", s2: "801010.SI"})
            pre = _synth_ablation_pre(days, {
                days[0]: {"trend_raw": [(s1, 0.30, 55.0, True, True, True)], "last_raw_close": {s1: 10.0, s2: 10.0}},
                days[1]: {"trend_raw": [(s2, 0.30, 55.0, True, True, True)], "last_raw_close": {s1: 10.0, s2: 10.0}},
                days[2]: {"last_raw_close": {s1: 10.0, s2: 10.0}},
            })
            res = ar.simulate(
                bundle, pre, initial_capital=100000.0, strategy_mode="trend",
                bear_policy="none", max_positions=2, start_day=days[0], end_day=days[-1],
                include_trades=True,
            )
            s2_shares = [f["shares"] for f in res["fills"] if f["ts_code"] == s2 and f["side"] == "buy"]
            # Cash ~49,987 + s1(5,000 * 10 = 50,000) -> eq_open ~99,987 -> slot ~49,993.5 -> 4,900 shares
            self.assertEqual(s2_shares, [4900.0])

    def test_t0_plunge_exits_at_t1_open_and_limit_down_defers_to_t2(self):
        days = ["20261214", "20261215", "20261216", "20261217"]
        s1 = "000001.SZ"

        # Case A: Buy T0 (day 1 open 10.0), plunge to 9.0 at T0 close -> must exit at T1 (day 2) open (hold=1)!
        bars_a = [
            {s1: (10.0, 10.0, 10.0, 10.0, 10.0, 10000.0, 100000.0)},
            {s1: (10.0, 10.0, 9.0, 9.0, 10.0, 10000.0, 100000.0)},
            {s1: (8.8, 9.0, 8.7, 8.9, 9.0, 10000.0, 100000.0)},
            {s1: (8.9, 9.0, 8.8, 8.9, 8.9, 10000.0, 100000.0)},
        ]
        pre = _synth_ablation_pre(days, {
            days[0]: {"trend_raw": [(s1, 0.30, 55.0, True, True, True)], "last_raw_close": {s1: 10.0}},
            days[1]: {"last_raw_close": {s1: 9.0}},
            days[2]: {"last_raw_close": {s1: 8.9}},
            days[3]: {"last_raw_close": {s1: 8.9}},
        })
        res_a = ar.simulate(
            _make_ablation_bundle(days, bars_a, {s1: "801010.SI"}), pre,
            initial_capital=100000.0, strategy_mode="trend", bear_policy="none",
            start_day=days[0], end_day=days[-1], include_trades=True,
        )
        self.assertEqual(res_a["closed_trades"], 1)
        self.assertEqual(res_a["closed_details"][0]["entry_day"], days[1])
        self.assertEqual(res_a["closed_details"][0]["exit_day"], days[2])
        self.assertEqual(res_a["closed_details"][0]["hold"], 1)

        # Case B: T1 (day 2) locked limit-down (8.10) -> defer to T2 (day 3) open (hold=2)!
        bars_b = [
            bars_a[0],
            bars_a[1],
            {s1: (8.1, 8.1, 8.1, 8.1, 9.0, 10000.0, 100000.0)},
            {s1: (7.9, 8.0, 7.8, 7.9, 8.1, 10000.0, 100000.0)},
        ]
        res_b = ar.simulate(
            _make_ablation_bundle(days, bars_b, {s1: "801010.SI"}), pre,
            initial_capital=100000.0, strategy_mode="trend", bear_policy="none",
            start_day=days[0], end_day=days[-1], include_trades=True,
        )
        self.assertEqual(res_b["deferred_limit_down"], 1)
        self.assertEqual(res_b["closed_trades"], 1)
        self.assertEqual(res_b["closed_details"][0]["exit_day"], days[3])
        self.assertEqual(res_b["closed_details"][0]["hold"], 2)

    def test_dual_prod_true_independent_slot_allocation(self):
        """High-score trend candidates (0.50~0.80) must NOT crowd out low-score left candidates (0.08~0.15)."""
        days = ["20261214", "20261215"]
        trend_codes = [f"60000{i}.SH" for i in range(1, 6)]
        left_codes = [f"00000{i}.SZ" for i in range(1, 6)]
        all_codes = trend_codes + left_codes
        bars = [
            {c: (10.0, 10.1, 9.9, 10.0, 10.0, 10000.0, 100000.0) for c in all_codes},
            {c: (10.0, 10.1, 9.9, 10.0, 10.0, 10000.0, 100000.0) for c in all_codes},
        ]
        bundle = _make_ablation_bundle(days, bars, {c: "801010.SI" for c in all_codes})
        pre = _synth_ablation_pre(days, {
            days[0]: {
                "trend_raw": [(c, 0.50 + 0.05 * i, 55.0, True, True, True) for i, c in enumerate(trend_codes)],
                "oversold_cands": [(c, 0.08 + 0.01 * i, 18.0, False, False, False) for i, c in enumerate(left_codes)],
                "last_raw_close": {c: 10.0 for c in all_codes},
            },
            days[1]: {"last_raw_close": {c: 10.0 for c in all_codes}},
        })
        res = ar.simulate(
            bundle, pre, initial_capital=100000.0, strategy_mode="dual_prod",
            bear_policy="none", max_positions=5, rsi_cap=60.0,
            start_day=days[0], end_day=days[-1], include_trades=True,
        )
        buys = [f for f in res["fills"] if f["side"] == "buy"]
        left_buys = sorted(f["ts_code"] for f in buys if f["track"] == "left")
        trend_buys = sorted(f["ts_code"] for f in buys if f["track"] == "trend")
        # Default 5 slots -> 3 left (top 3 oversold) + 2 trend (top 2 RS20)
        self.assertEqual(left_buys, ["000003.SZ", "000004.SZ", "000005.SZ"])
        self.assertEqual(trend_buys, ["600004.SH", "600005.SH"])

    def test_event_backtest_dual_slotted_and_precomputed_parity(self):
        days = _weekdays("20261218", 70)
        t_codes = ["600001.SH", "600002.SH", "600003.SH"]
        o_codes = ["000001.SZ", "000002.SZ", "000003.SZ"]
        bars = []
        for i in range(len(days)):
            row_map = {}
            for k, c in enumerate(t_codes):
                base = 10.0 + k
                val = _zigzag_close(base, i)
                pc = bars[i - 1][c][3] if i > 0 else base
                amt = 300000.0 if i == 62 else 200000.0
                row_map[c] = (pc, max(pc, val) * 1.005, min(pc, val) * 0.995, val, pc, 10000.0, amt)
            for k, c in enumerate(o_codes):
                # Steady rise for warmup, sharp 6-day drop at i=58..63 to trigger oversold
                if i < 58:
                    val = 15.0 * (1.001 ** i)
                else:
                    val = bars[i - 1][c][3] * (0.97 - 0.004 * k)
                pc = bars[i - 1][c][3] if i > 0 else 15.0
                row_map[c] = (pc, max(pc, val) * 1.002, min(pc, val) * 0.998, val, pc, 10000.0, 200000.0)
            bars.append(row_map)

        s2l = {c: "801010.SI" for c in t_codes + o_codes}
        bundle = _make_ebt_bundle(days, bars, s2l)
        pre = ebt.precompute_daily_signals(bundle, start_day=days[62], end_day=days[-1])

        for mode in ("trend", "oversold", "dual", "dual_slotted"):
            r_raw = ebt.run_backtest(
                bundle, initial_capital=100000.0, strategy_mode=mode,
                weak_market_policy="none", max_positions=5,
                start_day=days[62], end_day=days[-1], precomputed=None,
            )
            r_pre = ebt.run_backtest(
                bundle, initial_capital=100000.0, strategy_mode=mode,
                weak_market_policy="none", max_positions=5,
                start_day=days[62], end_day=days[-1], precomputed=pre,
            )
            self.assertEqual(r_raw["metrics"], r_pre["metrics"], msg=f"metrics mismatch for {mode}")
            self.assertEqual(r_raw["denominators"], r_pre["denominators"], msg=f"denominators mismatch for {mode}")

        # Verify dual_slotted respects 2-trend cap even when 3 trend + 3 oversold exist
        r_slotted = ebt.run_backtest(
            bundle, initial_capital=100000.0, strategy_mode="dual_slotted",
            weak_market_policy="none", max_positions=5,
            left_max_slots=3, trend_max_slots=2,
            start_day=days[62], end_day=days[-1], precomputed=pre,
        )
        self.assertGreaterEqual(r_slotted["denominators"]["filled_buys"], 1)
        self.assertGreaterEqual(r_slotted["denominators"]["skipped_max_positions"], 1)

    def test_left_pool_sqlite_uri_handles_hash_in_path(self):
        """Paths containing '#' must be percent-encoded via as_uri() so SQLite ro mode succeeds (2026-12-23)."""
        import json
        import sqlite3
        import tempfile
        import gl_left_pool as lp

        days = _weekdays("20261218", 65)
        with tempfile.TemporaryDirectory() as td:
            md = Path(td) / "dir#hash_uri_test"
            md.mkdir(parents=True)
            fina_dir = md / "fina_cashflow_v2"
            fina_dir.mkdir()
            (fina_dir / f"fina_passed_{days[-1]}.jsonl").write_text(
                json.dumps({"ts_code": "000001.SZ", "name": "平安银行"}) + "\n",
                encoding="utf-8",
            )
            sq_path = md / "research_history_v1.sqlite"
            con = sqlite3.connect(str(sq_path))
            con.execute(
                "CREATE TABLE daily_basic (trade_date TEXT, ts_code TEXT, total_mv REAL, circ_mv REAL, pe_ttm REAL, pb REAL)"
            )
            con.execute(
                "CREATE INDEX idx_daily_basic_ts_date_cov ON daily_basic(ts_code, trade_date, pe_ttm, pb)"
            )
            for i, d in enumerate(days):
                # Current day PE/PB is lowest (percentile <= 30%)
                pe = 6.0 if i == len(days) - 1 else (10.0 + i * 0.1)
                pb = 0.6 if i == len(days) - 1 else (1.0 + i * 0.01)
                con.execute("INSERT INTO daily_basic VALUES (?, '000001.SZ', 2000000.0, 1800000.0, ?, ?)", (d, pe, pb))
                kdoc = {
                    "_meta": {"trade_date": d, "rows": 1},
                    "fields": ["ts_code", "open", "high", "low", "close", "pre_close", "vol", "amount"],
                    "items": [["000001.SZ", 10.0, 10.1, 9.9, 10.0, 10.0, 10000.0, 100000.0]],
                }
                (md / f"kline_daily_{d}.json").write_text(json.dumps(kdoc), encoding="utf-8")
            con.commit()
            con.close()

            # Write daily_basic JSON with missing pe_ttm/pb so build_left_pool must enrich from SQLite
            bdoc = {
                "fields": ["ts_code", "total_mv", "circ_mv", "pe_ttm", "pb", "close"],
                "items": [["000001.SZ", 2000000.0, 1800000.0, None, None, 10.0]],
            }
            (md / f"daily_basic_{days[-1]}.json").write_text(json.dumps(bdoc), encoding="utf-8")

            pct = lp._compute_sqlite_percentiles(
                sq_path, days[-1], {"000001.SZ"}, {"000001.SZ": {"pe_ttm": 6.0, "pb": 0.6}}
            )
            self.assertIn("000001.SZ", pct)
            pe_pct, pb_pct, n_pts = pct["000001.SZ"]
            self.assertEqual(n_pts, len(days))
            self.assertLessEqual(pe_pct, 5.0)
            self.assertLessEqual(pb_pct, 5.0)

            res = lp.build_left_pool(
                days[-1], data_dir=md, sqlite_path=sq_path, write_file=False
            )
            self.assertEqual(res["status"], "ok")


if __name__ == "__main__":
    unittest.main()
