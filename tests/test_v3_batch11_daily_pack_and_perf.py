# -*- coding: utf-8 -*-
"""Batch 11 isolated regression tests: daily_pack, oversold_screen perf,
pool_show enrichment, and fresh-install vanilla VCP compatibility.

Zero network calls, zero live/paper ledger writes.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import gl_blind_eval as be
import gl_daily_pack as dp
import gl_screening as gs


class TestBatch11DailyPack(unittest.TestCase):
    def test_fresh_install_cold_start_offline_and_network_down(self):
        """PR guarantee: clean user with empty dir, no SQLite, no token never crashes."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env_patch = {
                "TUSHARE_TOKEN": "",
                "GUANLAN_BOOKING_FOLLOWUP_ENABLED": "0",
            }
            with patch.dict(os.environ, env_patch, clear=False):
                # 1. Offline mode
                pack_off = dp.build_daily_pack(
                    root, {"date": "2026-12-18", "offline": True}, host=None
                )
                self.assertEqual(pack_off["status"], "ok")
                self.assertEqual(pack_off["schema"], "guanlan.daily_pack.v1")
                self.assertEqual(pack_off["pools"]["final_pool"]["status"], "not_built_yet")
                self.assertEqual(pack_off["pools"]["left_pool"]["status"], "not_built_yet")
                self.assertEqual(pack_off["holdings"]["real"]["status"], "empty")
                self.assertEqual(pack_off["holdings"]["paper"]["status"], "empty")
                self.assertEqual(pack_off["pending"]["booking_followup"]["status"], "disabled")
                self.assertEqual(pack_off["pending"]["blind_eval"]["status"], "empty")
                self.assertEqual(pack_off["pending"]["watchlist"]["status"], "empty")
                self.assertLess(pack_off["meta"]["payload_bytes_approx"], 16384)
                self.assertEqual(list(root.iterdir()), [])  # strictly zero writes

                # 2. Online mode with every host call raising exceptions
                def _boom(*_a, **_kw):
                    raise RuntimeError("network_unavailable")

                broken_host = SimpleNamespace(
                    DATA_LOCK=None,
                    market_check=_boom,
                    index_realtime=_boom,
                    market_temperature=_boom,
                    sector_rotation=_boom,
                    _sina_batch_quotes=_boom,
                )
                pack_net = dp.build_daily_pack(
                    root, {"date": "2026-12-18", "offline": False}, host=broken_host
                )
                self.assertEqual(pack_net["status"], "ok")
                self.assertEqual(pack_net["market"]["status"], "unavailable")
                self.assertEqual(pack_net["pools"]["final_pool"]["status"], "not_built_yet")
                self.assertEqual(pack_net["holdings"]["real"]["status"], "empty")
                self.assertLess(pack_net["meta"]["payload_bytes_approx"], 16384)

    def test_populated_workspace_triage_flags_and_compact_size(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = root / "market_data"
            md.mkdir()

            # Synthetic real positions: 1 calm, 1 near stop + unlock flagged, 1 missing quote
            (root / "positions.json").write_text(
                json.dumps({
                    "positions": [
                        {
                            "symbol": "600001", "name": "平稳测试", "status": "active",
                            "position_id": "pos.real.calm", "shares": 200,
                            "cost": 10.0, "stop_loss": 8.5, "target": 12.5,
                        },
                        {
                            "symbol": "600002", "name": "风控测试", "status": "active",
                            "position_id": "pos.real.risk", "shares": 100,
                            "cost": 20.0, "stop_loss": 19.6, "target": 24.0,
                        },
                        {
                            "symbol": "600003", "name": "缺价测试", "status": "active",
                            "position_id": "pos.real.miss", "shares": 100,
                            "cost": 15.0, "stop_loss": 13.0, "target": 18.0,
                        },
                    ]
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (root / "paper_positions.json").write_text(
                json.dumps({
                    "positions": [
                        {
                            "symbol": "000001", "name": "模拟样本", "status": "active",
                            "position_id": "pos.paper.1", "group": "exp",
                            "intent": "mean_reversion", "shares": 100,
                            "cost": 11.0, "stop_loss": 10.0, "target": 13.0,
                        }
                    ]
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (root / "real_exit_plans.jsonl").write_text(
                json.dumps({
                    "position_id": "pos.real.risk", "version": 2,
                    "hard_stop": 19.6, "confirmation": "close",
                    "target": 24.0, "target_action": "review",
                    "state": "active", "effective_at": "2026-12-18T15:00:00+08:00",
                }, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            (root / "watchlist.json").write_text(
                json.dumps({"stocks": [{"code": "600036", "name": "招商银行"}]}, ensure_ascii=False),
                encoding="utf-8",
            )
            # Pools + unlock report
            (md / "final_pool_20261218.json").write_text(
                json.dumps({
                    "_meta": {"trade_date": "20261218", "financial_policy": "cashflow-v2", "l1": 100, "l2": 20, "fina_pool": 10, "final": 2},
                    "items": [
                        {"code": "600519.SH", "name": "示例龙头", "industry": "白酒"},
                        {"code": "600002.SH", "name": "风控测试", "industry": "制造"},
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (md / "left_pool_20261218.json").write_text(
                json.dumps({
                    "_meta": {"trade_date": "20261218", "valuation_basis": "sqlite_3y_pct", "short_rebound_count": 1, "quality_mispriced_count": 1},
                    "short_rebound": [
                        {"code": "000858", "name": "超跌示例", "industry": "白酒", "entry_mode": "mean_reversion", "metrics": {"close": 120.0, "rsi6": 18.2, "bias20": -11.5}}
                    ],
                    "quality_mispriced": [
                        {"code": "000001", "name": "模拟样本", "industry": "银行", "entry_mode": "quality_mispriced", "metrics": {"close": 11.2, "pe_pct_3y": 22.0, "pb_pct_3y": 18.0}}
                    ],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (md / "unlock_report_20261218.json").write_text(
                json.dumps({
                    "items": [
                        {"ts_code": "600002.SH", "float_date": "2026-12-28", "level": "RED", "total_ratio": 0.12}
                    ]
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            be.seal_opportunity(
                root, opportunity_id="op_1", request_id="r_1", symbol="600519",
                as_of_date="2026-12-18", source_bucket="rule_candidate",
                raw_facts={"symbol": "600519", "close": 1400.0},
                q_baseline={"action": "include", "policy_version": "v5.0"},
            )

            mock_host = SimpleNamespace(
                DATA_LOCK=None,
                market_check=lambda: {"trend": "空头排列", "risk_factor": 0.5, "date": "2026-12-18", "action": "趋势轨严停新", "market_breadth": {"status": "ok", "sample_stocks": 5000, "advance_pct": 30.0}},
                index_realtime=lambda: {"status": "ok", "source": "tencent", "all_today": True, "indices": [{"code": "sh000300", "name": "沪深300", "price": 3800.0, "change_pct": -0.3, "is_today": True}]},
                market_temperature=lambda: {"status": "ok", "date": "2026-12-18", "mode": "completed_session", "score": 32},
                sector_rotation=lambda: {"mode": "full_rotation", "source_mode": "sw2021_constituent_composite", "data_as_of": "20261218", "calendar_verified": True, "coverage_complete": True, "all_sectors": [{"name": f"S{i}", "pct_5d": i - 3.0, "pct_20d": i - 2.0, "momentum": "uptrend" if i >= 4 else "downtrend"} for i in range(8)]},
                _sina_batch_quotes=lambda syms: [
                    {"代码": "600001", "最新价": 10.2, "涨跌幅": 1.0, "时间": "15:00:00"},
                    {"代码": "600002", "最新价": 19.9, "涨跌幅": -1.2, "时间": "15:00:00"},
                    {"代码": "000001", "最新价": 11.2, "涨跌幅": 0.5, "时间": "15:00:00"},
                ],
            )
            with patch.dict(os.environ, {"GUANLAN_BOOKING_FOLLOWUP_ENABLED": "0"}, clear=False):
                pack = dp.build_daily_pack(root, {"date": "2026-12-18"}, host=mock_host)

            self.assertEqual(pack["status"], "ok")
            self.assertEqual(pack["market"]["status"], "ok")
            self.assertEqual(pack["market"]["rotation"]["source_mode"], "sw2021_constituent_composite")
            self.assertEqual(len(pack["market"]["rotation"]["top5_5d"]), 5)
            self.assertEqual(len(pack["market"]["rotation"]["bottom5_5d"]), 5)
            self.assertEqual(len(pack["market"]["rotation"]["top5_20d"]), 5)
            self.assertEqual(pack["market"]["rotation"]["top5_5d"][0]["name"], "S7")
            self.assertEqual(pack["market"]["rotation"]["bottom5_5d"][0]["name"], "S0")
            self.assertIn("sector_rotation", pack["market"]["timings_ms"])
            self.assertEqual(pack["pools"]["final_pool"]["count"], 2)
            self.assertEqual(pack["pools"]["left_pool"]["short_rebound_count"], 1)
            self.assertEqual(pack["pools"]["left_pool"]["quality_mispriced_count"], 1)
            self.assertEqual(pack["pools"]["event_flags"]["flagged_count"], 1)
            self.assertIn("600002", pack["pools"]["event_flags"]["flags"])

            real_by_sym = {it["symbol"]: it for it in pack["holdings"]["real"]["items"]}
            self.assertFalse(real_by_sym["600001"]["needs_deep_review"])
            self.assertTrue(real_by_sym["600002"]["needs_deep_review"])
            self.assertIn("near_or_below_stop", real_by_sym["600002"]["review_triggers"])
            self.assertIn("event_risk_flagged", real_by_sym["600002"]["review_triggers"])
            self.assertEqual(real_by_sym["600002"]["exit_plan"]["version"], 2)
            # Missing quote must NOT substitute cost as price
            self.assertIsNone(real_by_sym["600003"]["price"])
            self.assertIn("quote_missing", real_by_sym["600003"]["review_triggers"])
            self.assertEqual(pack["holdings"]["real"]["needs_deep_review_symbols"], ["600002", "600003"])
            self.assertEqual(pack["pending"]["blind_eval"]["today_sealed"], 1)
            self.assertEqual(pack["pending"]["watchlist"]["count"], 1)
            self.assertLess(pack["meta"]["payload_bytes_approx"], 25600)


class TestBatch11OversoldPerf(unittest.TestCase):
    def test_mode_both_single_fetch_and_short_circuit(self):
        basic_map = {
            # Small cap (<100 yi) -> must short-circuit expensive fetches
            "000001": {"total_mv": 500_000, "pe_ttm": 12.0},
            # Large cap, NOT pulled back -> must short-circuit expensive fetches
            "000002": {"total_mv": 3_000_000, "pe_ttm": 15.0},
            # Large cap, pulled back -> must run full quality_mispriced checks & PASS
            "000003": {"total_mv": 3_000_000, "pe_ttm": 12.0},
        }
        kline_map = {
            "000001": {"latest": {"日期": "2026-12-18", "开盘": 10.0, "收盘": 9.8, "MA20": 11.0, "BOLL中": 11.0, "BOLL下": 9.5, "BIAS20": -10.9, "RSI6": 19.0, "地量比60": 0.6, "ATR": 0.4}},
            "000002": {"latest": {"日期": "2026-12-18", "开盘": 10.0, "收盘": 10.5, "MA20": 10.0, "BOLL中": 10.0, "BOLL下": 9.0, "BIAS20": 5.0, "RSI6": 58.0, "地量比60": 0.9, "ATR": 0.4}},
            "000003": {"latest": {"日期": "2026-12-18", "开盘": 10.0, "收盘": 10.1, "MA20": 11.0, "BOLL中": 11.0, "BOLL下": 9.8, "BIAS20": -8.2, "RSI6": 28.0, "地量比60": 0.8, "ATR": 0.4}},
        }
        with patch.object(gs, "_get_daily_basic", side_effect=lambda s: basic_map[s]) as m_basic, \
             patch.object(gs, "get_kline_with_indicators", side_effect=lambda s, days=80: kline_map[s]) as m_kline, \
             patch.object(gs, "_get_valuation_percentile", return_value={"pe_ttm": {"percentile": 20.0}, "pb": {"percentile": 25.0}}) as m_val, \
             patch.object(gs, "_get_fina_indicator_v4", return_value={"roe_used": 14.0, "ocf_to_or": 0.18}) as m_fina, \
             patch.object(gs, "_get_industry", return_value="食品饮料") as m_ind:
            res = gs.oversold_screen(["000001", "000002", "000003"], mode="both")

        self.assertEqual(res["status"], "ok")
        self.assertFalse(res["truncated"])
        self.assertEqual(res["checked"], 3)
        # Single-fetch guarantee: 3 calls total instead of 6!
        self.assertEqual(m_basic.call_count, 3)
        self.assertEqual(m_kline.call_count, 3)
        # Short-circuit guarantee: only 000003 triggers expensive valuation/fina/industry fetches
        self.assertEqual(m_val.call_count, 1)
        self.assertEqual(m_fina.call_count, 1)
        self.assertEqual(m_ind.call_count, 1)
        qm_by_sym = {it["symbol"]: it for it in res["quality_mispriced"]["items"]}
        self.assertTrue(qm_by_sym["000001"]["metrics"].get("skipped_expensive_fetch"))
        self.assertTrue(qm_by_sym["000002"]["metrics"].get("skipped_expensive_fetch"))
        self.assertEqual(qm_by_sym["000003"]["verdict"], "PASS")
        self.assertEqual(res["passed_symbols"], ["000003"])

    def test_soft_timeout_truncates_gracefully(self):
        fake_basic = {"total_mv": 3_000_000, "pe_ttm": 12.0}
        fake_kline = {"latest": {"日期": "2026-12-18", "开盘": 10.0, "收盘": 10.5, "MA20": 10.0, "BOLL中": 10.0, "BOLL下": 9.0, "BIAS20": 5.0, "RSI6": 58.0, "地量比60": 0.9, "ATR": 0.4}}
        clock_vals = iter([100.0, 200.0, 200.1])
        with patch.object(gs, "_get_daily_basic", return_value=fake_basic), \
             patch.object(gs, "get_kline_with_indicators", return_value=fake_kline), \
             patch("time.monotonic", side_effect=lambda: next(clock_vals, 250.0)):
            res = gs.oversold_screen(["600001", "600002", "600003"], mode="both", max_seconds=50)

        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["truncated"])
        self.assertEqual(res["checked"], 1)
        self.assertEqual(res["remaining_symbols"], ["600002", "600003"])


class TestBatch11PoolShowAndAlignment(unittest.TestCase):
    def test_pool_show_attaches_left_pool_and_event_flags(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            md = tmp / "market_data"
            md.mkdir()
            (md / "final_pool_20261218.json").write_text(
                json.dumps({
                    "_meta": {"trade_date": "20261218", "financial_policy": "cashflow-v2"},
                    "items": [{"code": "600001.SH", "name": "示例A", "industry": "银行"}],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (md / "left_pool_20261218.json").write_text(
                json.dumps({
                    "_meta": {"trade_date": "20261218", "valuation_basis": "sqlite_3y_pct"},
                    "short_rebound": [],
                    "quality_mispriced": [{"code": "600002", "name": "示例B", "industry": "食品", "entry_mode": "quality_mispriced", "metrics": {"close": 12.3, "rsi6": 29.0}}],
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (md / "unlock_report_20261218.json").write_text(
                json.dumps({"items": [{"ts_code": "600002.SH", "float_date": "2026-12-25", "level": "YELLOW", "total_ratio": 0.05}]}, ensure_ascii=False),
                encoding="utf-8",
            )
            script = (
                f"import sys; from pathlib import Path; "
                f"sys.path.insert(0, {str(PLUGIN_DIR)!r}); "
                f"import pool_show; pool_show.DATA_DIR = Path({str(md)!r}); "
                f"sys.argv = ['pool_show.py', '20261218']; pool_show.main()"
            )
            proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, encoding="utf-8", check=True)
            out = json.loads(proc.stdout)
            self.assertEqual(out["status"], "ok")
            self.assertEqual(out["left_pool"]["status"], "ok")
            self.assertTrue(out["left_pool"]["date_matched"])
            self.assertEqual(out["left_pool"]["quality_mispriced_count"], 1)
            self.assertEqual(out["event_flags"]["flagged_count"], 1)
            self.assertIn("600002", out["event_flags"]["flags"])

    def test_daily_pack_registered_in_manifest_main_and_toolbox(self):
        manifest = json.loads((PLUGIN_DIR / "plugin-manifest.json").read_text(encoding="utf-8"))
        cmds = [c["commandIdentifier"] for c in manifest["capabilities"]["invocationCommands"]]
        self.assertEqual(len(cmds), 45)
        self.assertIn("daily_pack", cmds)
        self.assertIn("catalyst_review", cmds)

        main_src = (PLUGIN_DIR / "main.py").read_text(encoding="utf-8")
        self.assertIn('elif action == "daily_pack":', main_src)

        tvs_path = PLUGIN_DIR.parents[1] / "TVStxt" / "GuanLanToolBox.txt"
        if not tvs_path.is_file():
            tvs_path = PLUGIN_DIR / "GuanLanToolBox.txt"
        tvs = tvs_path.read_text(encoding="utf-8")
        missing = [c for c in cmds if c not in tvs]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
