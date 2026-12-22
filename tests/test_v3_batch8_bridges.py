# -*- coding: utf-8 -*-
"""Batch 8 isolated unit tests: left pool, event flags, seal_from_pool, monthly appendix, UI IDs.

Pure temp dirs and zero network / zero live ledger writes.
"""
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from filelock import FileLock

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import calibration_monthly
import gl_blind_eval
import gl_event_flags
import gl_left_pool


def _write_day_file(md: Path, day: str, rows: list[list]) -> None:
    payload = {
        "_meta": {"trade_date": day},
        "fields": ["ts_code", "open", "high", "low", "close", "pre_close", "vol", "amount"],
        "items": rows,
    }
    (md / f"kline_daily_{day}.json").write_text(json.dumps(payload), encoding="utf-8")


def _write_basic(md: Path, day: str, rows: list[list]) -> None:
    payload = {
        "_meta": {"trade_date": day},
        "fields": ["ts_code", "close", "total_mv", "circ_mv", "pe_ttm", "pb"],
        "items": rows,
    }
    (md / f"daily_basic_{day}.json").write_text(json.dumps(payload), encoding="utf-8")


def _gen_days(n: int = 65) -> list[str]:
    out = []
    cur = date(2026, 9, 1)
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=1)
    return out


class TestV3Batch8Bridges(unittest.TestCase):
    def test_left_pool_pre_close_chaining_dual_tracks_and_suspended_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = Path(tmp)
            days = _gen_days(65)
            last_day = days[-1]

            # Build 65 trading days:
            # 600001.SH: steady 20.0 -> sharp 10-to-1 split on day 40 (pre_close jump) -> oversold + dry vol + green candle on last day
            # 600002.SH: in fina_codes, moderate pullback below MA20, low PE -> quality_mispriced only
            # 600003.SH: suspended on last day (vol=0) -> must NOT appear
            for i, d in enumerate(days):
                # 600001.SH
                if i < 40:
                    p1_pre, p1_c, p1_o, v1 = 20.0, 20.0, 20.0, 1000.0
                elif i == 40:
                    # Ex-split: raw drops 20 -> 10, pre_close=10 signals split (no crash!)
                    p1_pre, p1_c, p1_o, v1 = 10.0, 10.0, 10.0, 1000.0
                elif i < 64:
                    step = (i - 40)
                    px = max(7.8, 10.0 - step * 0.08)
                    p1_pre, p1_c, p1_o = round(px + 0.08, 2), round(px, 2), round(px + 0.04, 2)
                    v1 = 200.0 if i >= 60 else 1000.0
                else:
                    # Last day: green candle close >= open, dry vol (avg last 5 = 200 / avg60 ~ 933 < 0.70), deep below MA20
                    p1_pre, p1_o, p1_c, v1 = 8.08, 7.80, 7.90, 200.0

                # 600002.SH: quality pullback (flat at 10.0 then 9.2 on last 2 days)
                if i < 62:
                    p2_pre, p2_o, p2_c, v2 = 10.0, 10.0, 10.0, 500.0
                else:
                    p2_pre, p2_o, p2_c, v2 = 10.0 if i == 62 else 9.3, 9.3, 9.2, 600.0

                # 600003.SH: suspended on last day
                p3_pre, p3_o, p3_c, v3 = 10.0, 8.0, 8.1, (0.0 if i == 64 else 500.0)

                _write_day_file(md, d, [
                    ["600001.SH", p1_o, max(p1_o, p1_c), min(p1_o, p1_c), p1_c, p1_pre, v1, 10000.0],
                    ["600002.SH", p2_o, max(p2_o, p2_c), min(p2_o, p2_c), p2_c, p2_pre, v2, 10000.0],
                    ["600003.SH", p3_o, max(p3_o, p3_c), min(p3_o, p3_c), p3_c, p3_pre, v3, 0.0],
                ])

            _write_basic(md, last_day, [
                ["600001.SH", 7.90, 2_000_000.0, 2_000_000.0, 12.0, 1.5],
                ["600002.SH", 9.20, 3_000_000.0, 3_000_000.0, 14.0, 1.8],
                ["600003.SH", 8.10, 2_000_000.0, 2_000_000.0, 10.0, 1.2],
            ])
            (md / "industry_map.json").write_text(json.dumps({
                "600001.SH": {"name": "样本超跌", "industry": "食品饮料"},
                "600002.SH": {"name": "样本错杀", "industry": "银行"},
                "600003.SH": {"name": "样本停牌", "industry": "钢铁"},
            }), encoding="utf-8")

            res = gl_left_pool.build_left_pool(
                last_day,
                data_dir=md,
                fina_codes={"600001.SH", "600002.SH"},
                sqlite_path=md / "nonexistent.sqlite",
                write_file=True,
            )
            self.assertEqual(res["status"], "ok")
            self.assertTrue((md / f"left_pool_{last_day}.json").is_file())
            self.assertEqual(res["_meta"]["valuation_basis"], "daily_basic_fallback")

            sr_codes = [r["code"] for r in res["short_rebound"]]
            qm_codes = [r["code"] for r in res["quality_mispriced"]]
            all_codes = [r["code"] for r in res["items"]]

            self.assertIn("600001", sr_codes)
            self.assertIn("600001", qm_codes)
            self.assertIn("600002", qm_codes)
            self.assertNotIn("600002", sr_codes)
            self.assertNotIn("600003", all_codes)
            # Deduplicated item for 600001 carries both tracks
            item_1 = next(r for r in res["items"] if r["code"] == "600001")
            self.assertEqual(item_1["tracks"], ["short_rebound", "quality_mispriced"])

    def test_event_flags_unlock_window_and_negative_earnings_without_dropping(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = Path(tmp)
            (md / "unlock_report_20261218.json").write_text(json.dumps({
                "items": [
                    {"ts_code": "600001.SH", "float_date": "20270105", "level": "RED", "total_ratio": 0.55},
                    {"ts_code": "600002.SH", "float_date": "20270215", "level": "RED", "total_ratio": 0.60},  # >30d ignored
                    {"ts_code": "600003.SH", "float_date": "20261225", "level": "YELLOW", "total_ratio": 0.12},
                ]
            }), encoding="utf-8")
            (md / "earnings_forecast_20261218.json").write_text(json.dumps([
                {"股票代码": "600001", "公告日期": "2026-12-10", "预告类型": "首亏"},
                {"股票代码": "600002", "公告日期": "2026-12-10", "预告类型": "预增"},
                {"股票代码": "600004", "公告日期": "2026-12-25", "预告类型": "预亏"},  # future ann ignored
            ]), encoding="utf-8")

            res = gl_event_flags.annotate_pool_events(
                ["600001", "600002", "600003", "600004"], md, as_of_date="2026-12-20"
            )
            self.assertEqual(res["status"], "ok")
            flags = res["flags"]
            self.assertEqual(len(flags["600001"]), 2)
            self.assertEqual({f["kind"] for f in flags["600001"]}, {"unlock", "earnings"})
            self.assertNotIn("600002", flags)
            self.assertEqual(flags["600003"][0]["level"], "YELLOW")
            self.assertNotIn("600004", flags)

    def test_blind_eval_seal_from_pool_clean_idempotent_and_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md = root / "market_data"
            md.mkdir()
            days = _gen_days(25)
            last_day = days[-1]
            syms = [f"60000{i}" for i in range(1, 7)]
            for i, d in enumerate(days):
                rows = [[f"{s}.SH", 10.0, 10.5, 9.8, 10.0 + (i % 3) * 0.1, 10.0, 1000.0, 10000.0] for s in syms]
                _write_day_file(md, d, rows)
            _write_basic(md, last_day, [[f"{s}.SH", 10.1, 2_000_000.0, 2_000_000.0, 15.0, 1.8] for s in syms])
            (md / f"final_pool_{last_day}.json").write_text(json.dumps({
                "_meta": {"trade_date": last_day},
                "items": [{"code": s, "name": s, "industry": "银行"} for s in syms],
            }), encoding="utf-8")

            first = gl_blind_eval.blind_eval_dispatch(root, {
                "action": "seal_from_pool",
                "as_of_date": last_day,
                "max_count": 10,  # must clamp to daily_cap=4
            })
            self.assertEqual(first["status"], "ok")
            self.assertEqual(first["sealed_count"], 4)
            self.assertEqual(first["replayed_count"], 0)
            self.assertEqual(len(first["items"]), 4)
            for it in first["items"]:
                self.assertEqual(it["blind_status"], "BLIND_READY")
                self.assertNotIn("q_baseline", json.dumps(it["blind_packet"]))

            second = gl_blind_eval.blind_eval_dispatch(root, {
                "action": "seal_from_pool",
                "as_of_date": last_day,
            })
            self.assertEqual(second["sealed_count"], 0)
            self.assertEqual(second["replayed_count"], 4)

    def test_calibration_report_attaches_blind_appendix_and_six_dim_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "judgments.jsonl").write_text("", encoding="utf-8")
            (root / "results.jsonl").write_text("", encoding="utf-8")
            lock = FileLock(str(root / "test.lock"), timeout=5)
            rep = calibration_monthly.calibration_report(root, lock)
            self.assertEqual(rep["status"], "ok")
            self.assertIn("blind_eval_appendix", rep)
            self.assertEqual(rep["blind_eval_appendix"]["verdict"], "INSUFFICIENT_SAMPLE_DESCRIPTIVE_ONLY")
            self.assertIn("six_dim_index", rep)
            self.assertEqual(set(rep["six_dim_index"].keys()), {
                "strategy_return",
                "indicator_ablation",
                "screening_funnel",
                "timing_execution",
                "independent_judgment",
                "market_regime",
            })

    def test_ui_files_contain_batch8_ids_and_cache_bust(self):
        html = (BASE / "ui" / "index.html").read_text(encoding="utf-8")
        app_js = (BASE / "ui" / "app.js").read_text(encoding="utf-8")
        for dom_id in (
            "market-left-pool-card",
            "market-left-pool-meta",
            "market-left-pool-filter",
            "market-left-pool-count",
            "market-left-pool-table",
            "drawer-sizing-box",
            "drawer-size-entry",
            "drawer-size-high",
            "drawer-size-stop",
            "drawer-size-btn",
            "drawer-size-result",
        ):
            self.assertIn(f'id="{dom_id}"', html)
        for js_id in (
            "market-left-pool-meta",
            "market-left-pool-filter",
            "market-left-pool-count",
            "market-left-pool-table",
            "drawer-size-entry",
            "drawer-size-high",
            "drawer-size-stop",
            "drawer-size-btn",
            "drawer-size-result",
        ):
            self.assertIn(f"$('{js_id}')", app_js)
        self.assertRegex(html, r"app\.js\?v=2026122\db\d+")
        self.assertIn("rsiVal > 60", app_js)
        self.assertIn("latest_review", app_js)


if __name__ == "__main__":
    unittest.main()
