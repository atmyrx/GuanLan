"""Batch 14 regression tests: signal kernel unification, bear_policy config, and kline_archive fallback."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gl_ablation_research as gar
import gl_screening as gs
import gl_signal_kernel as gsk
import kline_archive
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class SignalKernelEquivalenceTests(unittest.TestCase):
    def test_short_rebound_gate_matches_screening(self):
        # Passing case: >=100yi, PE in (0,25], BIAS20<-10, vol_dry60<0.70, close>=open
        kline = {
            "latest": {
                "日期": "2026-12-22",
                "收盘": 8.8,
                "开盘": 8.7,
                "MA20": 10.0,
                "BOLL中": 10.0,
                "BOLL下": 9.0,
                "RSI6": 18.0,
                "ATR": 0.4,
                "BIAS20": -12.0,
                "地量比60": 0.50,
            },
        }
        basic = {"total_mv": 1500000.0, "pe_ttm": 15.0}
        row = gs._eval_oversold_short_rebound("600000", basic, kline)
        self.assertEqual(row["verdict"], "PASS", row)
        self.assertEqual(row["failed_gates"], [])

        direct = gsk.eval_short_rebound_gates(
            mv_yi=row["metrics"]["mv_yi"],
            pe_ttm=row["metrics"]["pe_ttm"],
            close=row["metrics"]["close"],
            open_px=row["metrics"]["open"],
            bias20=row["metrics"]["bias20"],
            rsi6=row["metrics"]["rsi"],
            boll_dn=row["metrics"]["boll_dn"],
            vol_dry60=row["metrics"]["vol_dry60"],
        )
        self.assertTrue(direct["passed"])

        # Failing case: high vol_dry60 and bearish candle
        fail = gsk.eval_short_rebound_gates(
            mv_yi=120.0,
            pe_ttm=12.0,
            close=8.5,
            open_px=9.0,
            bias20=-12.0,
            rsi6=15.0,
            boll_dn=9.0,
            vol_dry60=0.85,
        )
        self.assertFalse(fail["passed"])
        self.assertTrue(any("地量" in g for g in fail["failed_gates"]))
        self.assertTrue(any("阴线" in g for g in fail["failed_gates"]))

    def test_short_rebound_supports_raw_candle_with_adjusted_boll(self):
        res = gsk.eval_short_rebound_gates(
            mv_yi=150.0,
            pe_ttm=18.0,
            close=95.0,
            open_px=9.8,
            bias20=-11.0,
            rsi6=19.0,
            boll_dn=96.0,
            vol_dry60=0.60,
            candle_close=10.0,
            candle_open=9.8,
        )
        self.assertTrue(res["passed"])

    def test_quality_mispriced_pullback_and_valuation_gates(self):
        pb_pass = gsk.eval_quality_mispriced_pullback_gates(
            mv_yi=120.0, close=9.5, ma20=10.0, bias20=-2.0, rsi6=45.0,
        )
        self.assertTrue(pb_pass["passed"])

        pb_fail = gsk.eval_quality_mispriced_pullback_gates(
            mv_yi=80.0, close=10.5, ma20=10.0, bias20=2.0, rsi6=55.0,
        )
        self.assertFalse(pb_fail["passed"])
        self.assertEqual(len(pb_fail["failed_gates"]), 2)

        val_missing = gsk.eval_quality_mispriced_valuation_gate(
            pe_pct=None, pb_pct=None, pe_ttm=12.0, pb=1.2, allow_absolute_fallback=False,
        )
        self.assertFalse(val_missing["passed"])
        self.assertEqual(val_missing["failed_gates"], ["历史估值分位数据缺失"])

        val_fb = gsk.eval_quality_mispriced_valuation_gate(
            pe_pct=None, pb_pct=None, pe_ttm=12.0, pb=1.2, allow_absolute_fallback=True,
        )
        self.assertTrue(val_fb["passed"])

        val_high = gsk.eval_quality_mispriced_valuation_gate(
            pe_pct=55.0, pb_pct=60.0, allow_absolute_fallback=False, pct_label="5年",
        )
        self.assertFalse(val_high["passed"])
        self.assertIn("5年估值分位偏高", val_high["failed_gates"][0])

    def test_ablation_precompute_separates_prod_kernel_and_legacy(self):
        # Build 65 trading days for one synthetic stock: drops sharply then stabilizes on low volume.
        days = [f"202401{d:02d}" for d in range(1, 31)] + [f"202402{d:02d}" for d in range(1, 31)] + [f"202403{d:02d}" for d in range(1, 6)]
        code = "600001.SH"
        bars_by_day = []
        basic_by_day = []
        mf_by_day = []
        hs_by_day = {}
        prev = 10.0
        for i, day in enumerate(days):
            if i < 55:
                cl = 10.0
                op = 10.0
                vol = 1000.0
            elif i < 64:
                cl = round(prev * 0.985, 2)
                op = prev
                vol = 300.0
            else:
                cl = round(prev * 1.005, 2)
                op = prev
                vol = 300.0
            bars_by_day.append({code: (op, max(op, cl) + 0.1, min(op, cl) - 0.1, cl, prev, vol, vol * cl)})
            basic_by_day.append({code: (1500000.0, 1200000.0, 15.0, 1.5)})
            mf_by_day.append({code: 100.0})
            hs_by_day[day] = 3500.0
            prev = cl

        bundle = {
            "days": days,
            "bars_by_day": bars_by_day,
            "basic_by_day": basic_by_day,
            "mf_by_day": mf_by_day,
            "hs300_by_day": hs_by_day,
            "stock_to_l1": {code: "801010.SI"},
            "l1_codes": ["801010.SI"],
        }
        pre = gar.precompute_3y_features(bundle, start_day=days[-1], end_day=days[-1], min_mv_wan=300000.0, min_avg_amount_k=100.0)
        last = pre["by_day"][days[-1]]
        self.assertEqual(len(last["oversold_cands"]), 1)
        self.assertEqual(last["oversold_cands"][0][0], code)
        # Legacy requires amount >= 0.8 * avg_amt; here vol shrunk to 30% so legacy rejects it!
        self.assertEqual(last["oversold_legacy_cands"], [])


class BearPolicyConfigAndGateTests(unittest.TestCase):
    def _load_main_risk_ns(self, plugin_dir):
        ns = {
            "PLUGIN_DIR": str(plugin_dir),
            "os": os,
            "sys": __import__("sys"),
            "json": json,
            "read_trades": lambda: [],
            "read_positions": lambda: [],
            "read_account": lambda: {"total_capital": 100000.0},
            "_load_risk_state": lambda: {},
            "_calc_fees": lambda *a: {"total_fee": 5.0},
            "_market_factor": gs._market_factor,
            "_LIFT_UNSET": object(),
            "datetime": __import__("datetime").datetime,
            "_RISK_DEFAULTS": {
                "single_trade_risk_pct": 0.02,
                "daily_circuit_breaker_pct": 0.03,
                "monthly_risk_cap_pct": 0.06,
                "consecutive_loss_halt": 3,
                "min_lot_threshold": 0.5,
                "bear_policy": "stop_new",
            },
        }
        functions_from(
            BASE / "main.py",
            [
                "_load_risk_config",
                "_mk_ex_proof_override",
                "_planned_buy_costs",
                "_consecutive_loss_count",
                "_today_realized_loss",
                "_risk_gate_check",
            ],
            ns,
        )
        return ns

    def test_risk_config_defaults_and_rejects_invalid_bear_policy(self):
        real_cfg = json.loads((BASE / "risk_config.json").read_text(encoding="utf-8"))
        self.assertEqual(real_cfg.get("bear_policy"), "stop_new")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ns = self._load_main_risk_ns(root)
            (root / "risk_config.json").write_text(json.dumps({"bear_policy": "proof_all_3"}), encoding="utf-8")
            self.assertEqual(ns["_load_risk_config"]()["bear_policy"], "proof_all_3")

            (root / "risk_config.json").write_text(json.dumps({"bear_policy": "yolo"}), encoding="utf-8")
            err = io.StringIO()
            with patch("sys.stderr", err):
                cfg = ns["_load_risk_config"]()
            self.assertEqual(cfg["bear_policy"], "stop_new")
            self.assertIn("REJECT bear_policy", err.getvalue())

    def test_gate_enforces_stop_new_vs_proof_all_3_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            ns = self._load_main_risk_ns(tmp)
            with patch.object(gs, "market_check", return_value={"trend": "空头排列"}), \
                 patch.object(gs, "_exemption_check", return_value={"exempt": True, "proofs": {"p1_sector_shelter": True}}) as ex_mock:
                res_stop = ns["_risk_gate_check"]("600000", 10.0, 100, 9.0, {"bear_policy": "stop_new", "single_trade_risk_pct": 0.02, "daily_circuit_breaker_pct": 0.03, "consecutive_loss_halt": 3, "min_lot_threshold": 0.5})
                self.assertEqual(res_stop["status"], "rejected")
                self.assertEqual(res_stop["gate"], "market_regime")
                self.assertEqual(res_stop["calc"]["bear_policy"], "stop_new")
                self.assertIn("stop_new", res_stop["message"])
                ex_mock.assert_not_called()

                res_proof = ns["_risk_gate_check"]("600000", 10.0, 100, 9.0, {"bear_policy": "proof_all_3", "single_trade_risk_pct": 0.02, "daily_circuit_breaker_pct": 0.03, "consecutive_loss_halt": 3, "min_lot_threshold": 0.5})
                self.assertIsNone(res_proof)
                ex_mock.assert_called_once()

                res_override = ns["_risk_gate_check"](
                    "600000", 10.0, 100, 9.0,
                    {"bear_policy": "stop_new", "single_trade_risk_pct": 0.02, "daily_circuit_breaker_pct": 0.03, "consecutive_loss_halt": 3, "min_lot_threshold": 0.5},
                    override={"override_market": True, "override_by": "翔", "override_reason": "unit test"},
                )
                self.assertIsNone(res_override)


class KlineArchivePublishFallbackTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows MoveFileExW fallback test")
    def test_publish_exclusive_fallback_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src1 = root / "src1.tmp"
            src2 = root / "src2.tmp"
            dst = root / "archive.zip"
            src1.write_text("first", encoding="utf-8")
            src2.write_text("second", encoding="utf-8")

            with patch("kline_archive.os.link", side_effect=PermissionError("WinError 5")):
                kline_archive._publish_exclusive(src1, dst)
                self.assertEqual(dst.read_text(encoding="utf-8"), "first")
                with self.assertRaises(FileExistsError):
                    kline_archive._publish_exclusive(src2, dst)
                self.assertEqual(dst.read_text(encoding="utf-8"), "first")


if __name__ == "__main__":
    unittest.main()
