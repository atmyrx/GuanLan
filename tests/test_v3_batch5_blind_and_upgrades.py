import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import gl_blind_eval as be
import gl_breadth
import gl_recommendations
import gl_screening
import gl_swap_compare as sc
import main as gl_main


def _weekdays(end_str: str, count: int) -> list[str]:
    d = datetime.strptime(end_str, "%Y%m%d").date()
    out = []
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return sorted(out)


def _write_daily(md: Path, day: str, rows: list[list]):
    doc = {
        "_meta": {"trade_date": day, "rows": len(rows)},
        "fields": ["ts_code", "open", "high", "low", "close", "pre_close", "vol", "amount"],
        "items": rows,
    }
    (md / f"kline_daily_{day}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


class TestBlindEvalE01E02(unittest.TestCase):
    def test_whitelist_leak_guard_immutability_and_reveal_gate(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Clean seal strips forbidden keys & never returns q_baseline
            clean_res = be.seal_opportunity(
                root,
                opportunity_id="op_1",
                request_id="req_seal_1",
                symbol="600519",
                as_of_date="2026-11-01",
                source_bucket="rule_candidate",
                raw_facts={
                    "symbol": "600519",
                    "close": 1400.0,
                    "rsi6": 52.0,
                    "verdict": "PASS",
                    "failed_gates": [],
                    "screening_scope": "screened_candidate",
                },
                q_baseline={"action": "include", "policy_version": "v5.0", "entry_ref": 1400.0},
            )
            self.assertEqual(clean_res["status"], "sealed")
            self.assertEqual(clean_res["blind_status"], "BLIND_READY")
            self.assertNotIn("q_baseline", clean_res)
            self.assertNotIn("verdict", clean_res["blind_packet"])
            self.assertNotIn("failed_gates", clean_res["blind_packet"])

            # 2. Sneaky leak inside whitelisted text field marks CONTAMINATED
            leak_res = be.seal_opportunity(
                root,
                opportunity_id="op_leak",
                request_id="req_seal_leak",
                symbol="000001",
                as_of_date="2026-11-01",
                source_bucket="rule_candidate",
                raw_facts={
                    "symbol": "000001",
                    "close": 11.0,
                    "events": ["Internal note: verdict=PASS from funnel"],
                },
                q_baseline={"action": "include", "policy_version": "v5.0"},
            )
            self.assertEqual(leak_res["blind_status"], "CONTAMINATED")
            self.assertTrue(len(leak_res["leak_warnings"]) >= 1)

            # 3. Reveal blocked before phase I judgment
            blocked = be.reveal_and_record_comparison(
                root, opportunity_id="op_1", request_id="req_h_1", branch="H",
                action="include", thesis="trying to peek",
            )
            self.assertEqual(blocked["status"], "rejected")
            self.assertEqual(blocked["reason"], "first_judgment_required_before_reveal")

            # 4. Record immutable phase I (within pre-open deadline)
            j1 = be.record_first_judgment(
                root, opportunity_id="op_1", request_id="req_i_1",
                action="veto", thesis="high valuation", counterevidence="strong brand",
                falsifier="margin expands >2pp",
                evaluated_at="2026-11-01T21:30:00+08:00",
            )
            self.assertEqual(j1["status"], "recorded")
            j_dup = be.record_first_judgment(
                root, opportunity_id="op_1", request_id="req_i_other",
                action="include", thesis="overwrite attempt", counterevidence="none", falsifier="none",
                evaluated_at="2026-11-01T21:35:00+08:00",
            )
            self.assertEqual(j_dup["status"], "rejected")
            self.assertEqual(j_dup["reason"], "first_judgment_immutable")

            # 5. Branch H blocked until Q baseline explicitly revealed; I2 keeps Q sealed
            h_early = be.reveal_and_record_comparison(
                root, opportunity_id="op_1", request_id="req_h_early",
                branch="H", action="veto", thesis="skipping reveal_q",
                evaluated_at="2026-11-01T21:40:00+08:00",
            )
            self.assertEqual(h_early["status"], "rejected")
            self.assertEqual(h_early["reason"], "baseline_not_revealed_yet")

            i2 = be.reveal_and_record_comparison(
                root, opportunity_id="op_1", request_id="req_i2_1",
                branch="I2", action="veto", thesis="second blind look",
                evaluated_at="2026-11-01T21:42:00+08:00",
            )
            self.assertEqual(i2["status"], "recorded")
            self.assertNotIn("q_baseline", i2)

            rq = be.reveal_q_baseline(
                root, opportunity_id="op_1", request_id="req_rq_1",
                evaluated_at="2026-11-01T21:45:00+08:00",
            )
            self.assertEqual(rq["status"], "revealed")
            self.assertEqual(rq["q_baseline"]["action"], "include")

            h = be.reveal_and_record_comparison(
                root, opportunity_id="op_1", request_id="req_h_ok",
                branch="H", action="veto", thesis="confirm veto after reveal",
                evaluated_at="2026-11-01T21:50:00+08:00",
            )
            self.assertEqual(h["status"], "recorded")
            self.assertEqual(h["q_baseline"]["action"], "include")

    def test_e02_section7_hand_vector_and_min_30_gate(self):
        # E02 §7 exact vector: Q includes all 3; returns -6%, +4%, +2%; H vetoes first 2, keeps 3rd.
        # Expected: mean_delta_all = +0.6667%, mean_delta_disagree = +1.0%, verdict=INSUFFICIENT_SAMPLE_DESCRIPTIVE_ONLY
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cases = [
                ("op_a", "600001", "veto", -6.0),
                ("op_b", "600002", "veto", 4.0),
                ("op_c", "600003", "include", 2.0),
            ]
            for oid, sym, h_act, ret_pct in cases:
                be.seal_opportunity(
                    root, opportunity_id=oid, request_id=f"s_{oid}", symbol=sym,
                    as_of_date="2026-11-01", source_bucket="rule_candidate",
                    raw_facts={"symbol": sym, "close": 10.0},
                    q_baseline={"action": "include", "policy_version": "v5.0"},
                )
                be.record_first_judgment(
                    root, opportunity_id=oid, request_id=f"i_{oid}",
                    action=h_act, thesis="t", counterevidence="c", falsifier="f",
                    evaluated_at="2026-11-01T21:30:00+08:00",
                )
                be.reveal_q_baseline(
                    root, opportunity_id=oid, request_id=f"rq_{oid}",
                    evaluated_at="2026-11-01T21:40:00+08:00",
                )
                be.reveal_and_record_comparison(
                    root, opportunity_id=oid, request_id=f"h_{oid}",
                    branch="H", action=h_act, thesis="confirm",
                    evaluated_at="2026-11-01T21:50:00+08:00",
                )
                be._append_event(root, {
                    "phase": "OUTCOME",
                    "opportunity_id": oid,
                    "horizon": 20,
                    "outcome_status": "matured",
                    "net_return_pct": ret_pct,
                })

            rep = be.build_blind_monthly_report(root, horizon=20, random_trials=200)
            self.assertEqual(rep["verdict"], "INSUFFICIENT_SAMPLE_DESCRIPTIVE_ONLY")
            ps = rep["paired_summary"]
            self.assertEqual(ps["matured_paired_count"], 3)
            self.assertEqual(ps["veto_count"], 2)
            self.assertEqual(ps["agreements_count"], 1)
            self.assertAlmostEqual(ps["mean_delta_all_pct"], 0.6667, places=3)
            self.assertAlmostEqual(ps["mean_delta_disagree_pct"], 1.0, places=3)
            self.assertIsNotNone(ps["random_veto_baseline_pct"])

    def test_settle_local_t1_and_limit_up_untradable(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = root / "market_data"
            md.mkdir()
            days = _weekdays("20261218", 25)
            for idx, d in enumerate(days):
                pc = 10.0
                if idx == 3:
                    # Limit up open on entry day for op_lu
                    lu_row = ["000002.SZ", 11.0, 11.0, 11.0, 11.0, 10.0, 1000.0, 10000.0]
                else:
                    lu_row = ["000002.SZ", 10.0, 10.2, 9.9, 10.0, 10.0, 1000.0, 10000.0]
                c1 = round(10.0 + idx * 0.1, 2)
                pc1 = 10.0 if idx == 0 else round(10.0 + (idx - 1) * 0.1, 2)
                _write_daily(md, d, [
                    ["000001.SZ", pc1, round(c1 + 0.3, 2), round(pc1 - 0.1, 2), c1, pc1, 1000.0, 10000.0],
                    lu_row,
                ])
            d_seal = f"{days[2][:4]}-{days[2][4:6]}-{days[2][6:8]}"
            be.seal_opportunity(
                root, opportunity_id="op_ok", request_id="r1", symbol="000001",
                as_of_date=d_seal, source_bucket="rule_candidate",
                raw_facts={"symbol": "000001"}, q_baseline={"action": "include"},
            )
            be.seal_opportunity(
                root, opportunity_id="op_lu", request_id="r2", symbol="000002",
                as_of_date=d_seal, source_bucket="rule_candidate",
                raw_facts={"symbol": "000002"}, q_baseline={"action": "include"},
            )
            out = be.settle_blind_outcomes(root, market_data_dir=md)
            self.assertEqual(out["status"], "ok")
            # op_ok settles 5d & 20d = 2; op_lu untradable for 5d & 20d = 2
            self.assertEqual(out["settled"], 2)
            self.assertEqual(out["untradable"], 2)


class TestBreadthAndSwap(unittest.TestCase):
    def test_market_breadth_synthetic_and_ex_div_immunity(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = Path(td)
            md = plugin / "market_data"
            md.mkdir()
            days = _weekdays("20261218", 65)
            for idx, d in enumerate(days):
                # 600001: rising steadily with 2:1 split on last day (must remain ABOVE MA20/MA60!)
                c1_prev = 20.0 * (1.002 ** (idx - 1)) if idx > 0 else 20.0
                if idx == 64:
                    pc1 = c1_prev * 0.5
                    c1 = pc1 * 1.01
                else:
                    pc1 = c1_prev
                    c1 = 20.0 * (1.002 ** idx)
                # 600002: falling -10% limit-down on last day
                c2_prev = 10.0 * (0.998 ** (idx - 1)) if idx > 0 else 10.0
                c2 = round(c2_prev * 0.90, 2) if idx == 64 else 10.0 * (0.998 ** idx)
                _write_daily(md, d, [
                    ["600001.SH", pc1, max(pc1, c1), min(pc1, c1), c1, pc1, 1000.0, 10000.0],
                    ["600002.SH", c2_prev, c2_prev, c2, c2, c2_prev, 1000.0, 10000.0],
                ])
            res = gl_breadth.compute_market_breadth(plugin)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["sample_stocks"], 2)
            self.assertEqual(res["advance_count"], 1)
            self.assertEqual(res["decline_count"], 1)
            self.assertEqual(res["limit_down_count"], 1)
            self.assertEqual(res["pct_above_ma20"], 50.0)
            self.assertEqual(res["pct_above_ma60"], 50.0)

    def test_swap_compare_hard_stop_buffer_and_executable(self):
        # 1. Hard stop override
        r_stop = sc.compare_swap(
            {"symbol": "600000", "price": 10.0, "shares": 1000, "expected_return_pct": 5.0, "hard_stop_triggered": True},
            {"symbol": "600036", "price": 35.0, "expected_return_pct": 6.0},
        )
        self.assertEqual(r_stop["result"]["recommendation"], "EXIT_CURRENT_FIRST")

        # 2. Small edge within friction + buffer -> HOLD_NO_TRADE_BUFFER
        r_hold = sc.compare_swap(
            {"symbol": "600000", "price": 10.0, "shares": 1000, "expected_return_pct": 4.0},
            {"symbol": "600036", "price": 35.0, "expected_return_pct": 4.5},
            no_trade_buffer_pct=1.5,
        )
        self.assertEqual(r_hold["result"]["recommendation"], "HOLD_NO_TRADE_BUFFER")

        # 3. Clear net advantage -> SWAP_CANDIDATE
        r_swap = sc.compare_swap(
            {"symbol": "600000", "price": 10.0, "shares": 1000, "expected_return_pct": 1.0, "stop_loss": 9.3},
            {"symbol": "600036", "price": 35.0, "expected_return_pct": 9.0, "stop_loss": 32.5},
            no_trade_buffer_pct=1.5,
        )
        self.assertEqual(r_swap["result"]["recommendation"], "SWAP_CANDIDATE")
        self.assertTrue(r_swap["result"]["swap_executable"])
        self.assertEqual(r_swap["result"]["paths"]["swap_to_candidate"]["executable_lots"], 2)

        # 4. Proceeds insufficient for 1 lot -> swap_executable=False
        r_small = sc.compare_swap(
            {"symbol": "600000", "price": 10.0, "shares": 100, "expected_return_pct": 1.0},
            {"symbol": "600519", "price": 1400.0, "expected_return_pct": 10.0},
        )
        self.assertFalse(r_small["result"]["swap_executable"])


class TestUpgradedPositionOversoldAndRecs(unittest.TestCase):
    def test_position_size_zone_upper_edge_and_capital_tiers(self):
        fake_kline = {"latest": {"ATR": 1.0, "收盘": 20.0}}
        cfg = {"single_trade_risk_pct": 0.02, "atr_stop_multiplier": 2.0, "min_lot_threshold": 0.5}
        with mock.patch.object(gl_main, "get_kline_with_indicators", return_value=fake_kline), \
             mock.patch.object(gl_main, "_market_factor", return_value=(1.0, "多头排列", None)), \
             mock.patch.object(gl_main, "read_account", side_effect=AssertionError("hypothetical must not read real account")):
            res = gl_main._position_size(
                "600000", entry=20.0, cfg=cfg,
                entry_high=21.0,
                capital_override=100000.0,
                capital_tiers=[20000.0, 100000.0, 500000.0],
            )
        self.assertEqual(res["status"], "success")
        r = res["result"]
        self.assertEqual(r["account_domain"], "hypothetical")
        self.assertEqual(r["stop_source"], "atr")
        self.assertIn("entry_high_sizing", r)
        self.assertTrue(r["upper_edge_risk_exceeded"])
        self.assertEqual(r["conservative_zone_shares"], min(r["shares_final"], r["entry_high_sizing"]["shares_final"]))
        self.assertEqual(len(r["scale_comparison"]), 3)
        self.assertLessEqual(r["scale_comparison"][0]["lots"], r["scale_comparison"][1]["lots"])
        self.assertLess(r["scale_comparison"][1]["lots"], r["scale_comparison"][2]["lots"])

    def test_oversold_screen_quality_mispriced_mode(self):
        fake_basic = {"total_mv": 5000000.0, "pe_ttm": 12.0}
        fake_kline = {"latest": {"日期": "2026-12-18", "收盘": 18.0, "开盘": 17.8, "MA20": 20.0, "BOLL中": 20.0, "BOLL下": 17.5, "RSI6": 30.0, "ATR": 0.6, "BIAS20": -10.0, "地量比60": 0.8}}
        fake_val_low = {"pe_ttm": {"percentile": 18.0}, "pb": {"percentile": 22.0}}
        fake_val_high = {"pe_ttm": {"percentile": 75.0}, "pb": {"percentile": 68.0}}
        fake_fina_ok = {"roe": 15.2, "roe_used": 15.2, "ocf_to_or": 0.18}

        with mock.patch.object(gl_screening, "_get_daily_basic", return_value=fake_basic), \
             mock.patch.object(gl_screening, "get_kline_with_indicators", return_value=fake_kline), \
             mock.patch.object(gl_screening, "_get_industry", return_value="食品饮料"), \
             mock.patch.object(gl_screening, "_get_fina_indicator_v4", return_value=fake_fina_ok):
            with mock.patch.object(gl_screening, "_get_valuation_percentile", return_value=fake_val_low):
                r_pass = gl_screening.oversold_screen(["600519"], mode="quality_mispriced")
                self.assertEqual(r_pass["entry_mode"], "quality_mispriced")
                self.assertEqual(r_pass["pass_count"], 1)
            with mock.patch.object(gl_screening, "_get_valuation_percentile", return_value=fake_val_high):
                r_fail = gl_screening.oversold_screen(["600519"], mode="quality_mispriced")
                self.assertEqual(r_fail["pass_count"], 0)
            with mock.patch.object(gl_screening, "_get_valuation_percentile", return_value=None):
                r_miss = gl_screening.oversold_screen(["600519"], mode="quality_mispriced")
                self.assertEqual(r_miss["pass_count"], 0)
                self.assertIn("历史估值分位数据缺失", r_miss["items"][0]["failed_gates"])

    def test_recommendations_optional_entry_mode(self):
        base = {
            "tier": "formal",
            "valid_on": "2026-12-21",
            "screening_scope": "screened_candidate",
            "entry_low": 10.0,
            "entry_high": 10.5,
            "conditions": "volume confirmation",
        }
        plan = {"stop_loss": 9.3, "target": 12.0}
        ok_none = gl_recommendations.normalize_recommendation(base, domain="real", plan=plan)
        self.assertNotIn("entry_mode", ok_none)

        ok_qm = gl_recommendations.normalize_recommendation({**base, "entry_mode": "quality_mispriced"}, domain="real", plan=plan)
        self.assertEqual(ok_qm["entry_mode"], "quality_mispriced")

        with self.assertRaises(ValueError):
            gl_recommendations.normalize_recommendation({**base, "entry_mode": "bogus_track"}, domain="real", plan=plan)


if __name__ == "__main__":
    unittest.main()
