# -*- coding: utf-8 -*-
"""Batch 13 isolated regression tests for GuanLan daily report fixes.

Covers:
1. gl_brief_delivery.prepare_current: send_permitted remains False,
   remaining_checks replaces one_shot_reservation with duplicate_check_via_tcr,
   and delivery_note is present.
2. gl_daily_pack._compact_breadth & _compact_market_section: full gl_breadth
   field passthrough and stale_archive flagging when archive lags target date.
3. gl_screening.batch_screen & gl_brief_screen.project_batch: REJECT flow
   short-circuit skips get_capital_flow, all-REJECT avoids false data_quality
   warning, and PASS missing flow remains strictly partial/flow_unverified.
4. gl_brief_tables._name & gl_brief_valuation.value_snapshot: full-width
   letters (e.g. 深桑达Ａ), *ST names, and read-only trade_history_fallback
   (including confirmed_fill.name like 青岛港).

Zero network calls, zero live/paper ledger writes.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import gl_brief_delivery as bd
import gl_brief_plain as bp
import gl_brief_screen as bs
import gl_brief_snapshot as bsnap
import gl_brief_tables as bt
import gl_brief_valuation as bv
import gl_daily_brief as db
import gl_daily_pack as dp
import gl_screening as gs


class TestBatch13DeliveryClarity(unittest.TestCase):
    def test_prepare_current_keeps_send_permitted_false_and_replaces_ghost_check(self):
        fake_facts = {
            "schema": "guanlan.daily_brief.v1",
            "status": "ok",
            "report_date": "2026-12-21",
            "captured_at": "2026-12-21T21:20:00+08:00",
            "facts_digest": "a" * 64,
            "account_data_complete": True,
            "benchmark": {"status": "ok", "code": "sh000300", "close": 3987.46, "change_pct": -0.08, "source": "tushare.index_daily", "trade_date": "2026-12-21"},
            "real": {"valuation": {"position_count": 0, "valued_count": 0}},
            "paper": {"valuation": {"position_count": 0, "valued_count": 0}},
        }
        fake_plain = {"business_digest": "b" * 64, "blocks": {"real": "", "paper": ""}}
        fake_prepared = {"schema": "guanlan.daily_copy.v1", "report_date": "2026-12-21", "business_digest": "b" * 64, "channels": {"email": {"subject": "s", "body": "e"}, "wecom": {"body": "w"}}}
        params = {
            "report_date": "2026-12-21",
            "expected_business_digest": "b" * 64,
            "sections": {k: "ok" for k in ("market", "real", "paper", "selection", "notes")},
            "summary": {k: "ok" for k in ("risk", "pending", "paper", "selection")},
        }
        with patch.object(db, "daily_brief", return_value=fake_facts), \
             patch.object(bd, "render_plain", return_value=fake_plain), \
             patch.object(bd, "compose_copy", return_value=fake_prepared), \
             patch.object(bd, "verify_copy", return_value={"status": "verified", "prepared_digest": "c" * 64}):
            out = bd.prepare_current(params, real_host=None, paper_host=None)

        self.assertEqual(out["status"], "prepared")
        self.assertIs(out["send_permitted"], False)
        self.assertIs(out["archived"], False)
        self.assertNotIn("one_shot_reservation", out["remaining_checks"])
        self.assertIn("duplicate_check_via_tcr", out["remaining_checks"])
        self.assertTrue(out.get("delivery_note"))


class TestBatch13BreadthAlignment(unittest.TestCase):
    def _sample_breadth(self, as_of_date):
        return {
            "status": "ok",
            "as_of_date": as_of_date,
            "source": "local_kline_archive_pre_close_chained",
            "sample_stocks": 5491,
            "advance_count": 4714,
            "decline_count": 777,
            "flat_count": 0,
            "advance_ratio_pct": 85.85,
            "pct_above_ma20": 62.1,
            "pct_above_ma60": 28.4,
            "equal_weight_return_pct": 1.82,
            "hs300_return_pct": -0.08,
            "ew_minus_hs300_pp": 1.90,
            "limit_up_count": 86,
            "limit_down_count": 10,
            "limit_down_ratio_pct": 0.18,
            "sector_up_count": 29,
            "sector_total_count": 31,
            "sector_diffusion_pct": 93.55,
            "breadth_regime": "broad_bounce_weak_index",
        }

    def test_compact_breadth_passthrough_and_target_match(self):
        out = dp._compact_breadth(self._sample_breadth("20261221"), target_date8="20261221")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["as_of_date"], "20261221")
        self.assertIs(out["is_target_date"], True)
        self.assertIs(out["stale"], False)
        for key in (
            "advance_ratio_pct",
            "equal_weight_return_pct",
            "hs300_return_pct",
            "ew_minus_hs300_pp",
            "sector_up_count",
            "sector_diffusion_pct",
            "breadth_regime",
        ):
            self.assertIn(key, out)

    def test_compact_breadth_marks_stale_archive_and_daily_pack_degrades(self):
        stale = dp._compact_breadth(self._sample_breadth("20261218"), target_date8="20261221")
        self.assertEqual(stale["status"], "stale_archive")
        self.assertIs(stale["stale"], True)
        self.assertIs(stale["is_target_date"], False)
        self.assertEqual(stale["as_of_date"], "20261218")
        self.assertEqual(stale["stale_reason"], "archive_as_of_20261218_behind_20261221")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock_host = SimpleNamespace(
                DATA_LOCK=None,
                market_check=lambda: {
                    "trend": "空头排列",
                    "risk_factor": 0.5,
                    "date": "2026-12-21",
                    "market_breadth": self._sample_breadth("20261218"),
                },
                index_realtime=lambda: {"status": "ok", "source": "tencent", "all_today": True, "indices": []},
                market_temperature=lambda: {"status": "ok", "date": "20261221", "score": 100, "advance": 4714, "decline": 777},
                sector_rotation=lambda: {"mode": "full_rotation", "data_as_of": "20261218", "all_sectors": []},
            )
            pack = dp.build_daily_pack(
                root,
                {"date": "2026-12-21", "include_pools": False, "include_holdings": False, "include_pending": False},
                host=mock_host,
            )
        self.assertEqual(pack["market"]["breadth"]["status"], "stale_archive")
        self.assertIn("market.breadth_stale", pack["meta"]["degraded_reasons"])


class TestBatch13BatchScreenShortCircuit(unittest.TestCase):
    def test_batch_screen_skips_flow_for_rejected_and_no_false_dq_warning(self):
        def fake_screen(sym):
            if sym == "603317":
                return {
                    "pass": True,
                    "screening_scope": "screened_candidate",
                    "Q2_能赚钱": {"state": "PASS"},
                    "Q5_安全垫": {"state": "PASS", "required": True, "verified_pass": True, "coverage_status": "evaluated", "reasons": []},
                    "details": {"close": 15.4, "RSI6": 54.1},
                }
            return {
                "pass": False,
                "screening_scope": "not_eligible",
                "Q2_能赚钱": {"state": "PASS"},
                "Q5_安全垫": {"state": "PASS", "required": True, "verified_pass": True, "coverage_status": "evaluated", "reasons": []},
                "rejected_by": ["RSI6=71.2>60超买"],
                "reason": "RSI6=71.2>60超买",
                "details": {"close": 173.0, "RSI6": 71.2},
            }

        fake_flow = {
            "_source": "Tushare",
            "recent_flow": [
                {"日期": "2026-12-18", "主力净流入万": 100.0},
                {"日期": "2026-12-21", "主力净流入万": 92.0},
            ],
        }
        with patch.object(gs, "stock_screen", side_effect=fake_screen), \
             patch.object(gs, "get_capital_flow", return_value=fake_flow) as m_flow, \
             patch.object(gs, "_flow_completed_days_confirmed", return_value=True), \
             patch.object(gs, "_generate_fv_hash", return_value="hash13"):
            mixed = gs.batch_screen(["603317", "688018", "688188"], with_flow=True, with_exemption=False)
            all_rej = gs.batch_screen(["688018", "688188"], with_flow=True, with_exemption=False)

        self.assertEqual(m_flow.call_count, 1)
        m_flow.assert_called_once_with("603317")
        self.assertEqual(mixed["meta"]["flow_mode"], "pass_only")
        by_sym = {r["symbol"]: r for r in mixed["summary"]}
        self.assertEqual(by_sym["688018"]["flow_skipped_reason"], "rejected_short_circuit")
        self.assertIsNone(by_sym["688018"]["flow_2d_sum"])
        self.assertNotIn("data_quality", all_rej)
        self.assertEqual(all_rej["meta"]["passed"], 0)
        self.assertEqual(all_rej["meta"]["flow_mode"], "pass_only")

    def test_project_batch_counts_short_circuit_and_keeps_pass_missing_strict(self):
        def _basis(sym):
            return {
                "stage": "checks_completed",
                "valuation_trade_date": "20261221",
                "valuation_code": f"{sym}.SH",
                "valuation_source": "Tushare daily_basic",
                "missing_basic": [],
                "fina_period": "20260930",
                "fina_ann_date": "20261030",
                "technical_symbol": sym,
                "technical_date": "2026-12-21",
                "missing_technical": [],
            }

        resolve = lambda s: f"{s}.SH"
        # Case 1: REJECT short-circuit only -> status ok, flow_missing empty, flow_skipped_rejected == 1
        rej_batch = bs.CheckedBatch(
            symbols=("688018",),
            summary={
                "688018": {
                    "symbol": "688018",
                    "verdict": "REJECT",
                    "screen_basis": _basis("688018"),
                    "screening_scope": "not_eligible",
                    "q2_state": "PASS",
                    "q5_state": "PASS",
                    "q5_verified_pass": True,
                    "missing_financial_inputs": [],
                    "screening_contract": "q5-corrective-v1",
                    "reason": "RSI6=71.2>60超买",
                    "close": 173.0,
                    "flow_2d_sum": None,
                    "flow_skipped_reason": "rejected_short_circuit",
                }
            },
            errors=(),
            details={},
            framework_hash="h",
            with_flow=True,
            with_exemption=False,
        )
        proj_rej = bs.project_batch(rej_batch, dates=["2026-12-18", "2026-12-21"], resolve_code=resolve)
        self.assertEqual(proj_rej["status"], "ok")
        self.assertEqual(proj_rej["flow_missing_symbols"], [])
        self.assertEqual(proj_rej["counts"]["flow_skipped_rejected"], 1)

        # Case 2: PASS missing flow -> still strictly partial & flow_unverified
        pass_batch = bs.CheckedBatch(
            symbols=("603317",),
            summary={
                "603317": {
                    "symbol": "603317",
                    "verdict": "PASS",
                    "screen_basis": _basis("603317"),
                    "screening_scope": "screened_candidate",
                    "q2_state": "PASS",
                    "q5_state": "PASS",
                    "q5_verified_pass": True,
                    "missing_financial_inputs": [],
                    "screening_contract": "q5-corrective-v1",
                    "reason": "",
                    "close": 15.4,
                    "flow_2d_sum": None,
                }
            },
            errors=(),
            details={"603317": {"Q5_安全垫": {"state": "PASS", "verified_pass": True}}},
            framework_hash="h",
            with_flow=True,
            with_exemption=False,
        )
        proj_pass = bs.project_batch(pass_batch, dates=["2026-12-18", "2026-12-21"], resolve_code=resolve)
        self.assertEqual(proj_pass["status"], "partial")
        self.assertEqual(proj_pass["flow_missing_symbols"], ["603317"])
        self.assertIn("flow_unverified", proj_pass["candidates"][0]["issues"])
        self.assertEqual(proj_pass["counts"]["flow_skipped_rejected"], 0)


class TestBatch13NameResolution(unittest.TestCase):
    def test_table_name_accepts_fullwidth_and_st(self):
        self.assertEqual(bt._name("深桑达Ａ"), "深桑达Ａ")
        self.assertEqual(bt._name("*ST样例"), "*ST样例")

    def test_valuation_trade_history_fallback_resolves_601298(self):
        ledgers = {
            "real": {
                "account": {"total_capital": 26811.75, "available_cash": 6735.90},
                "positions": [
                    {
                        "symbol": "601298",
                        "name": "601298",
                        "status": "active",
                        "position_id": "pos.real.qdg",
                        "shares": 100,
                        "cost": 10.0351,
                        "cost_basis_cents": 100351,
                        "basis_source": "legacy_unit_estimate_v1",
                    }
                ],
                "trades": [
                    {
                        "symbol": "601298",
                        "name": "601298",
                        "confirmed_fill": {"symbol": "601298", "name": "青岛港"},
                    }
                ],
            },
            "paper": {"account": {"paper_capital": 500000.0, "available_cash": 500000.0}, "positions": [], "trades": []},
        }
        snapshot = bsnap.BriefSnapshot(
            session="2026-12-21",
            captured_at="2026-12-21T21:20:00+08:00",
            ledger_digest=bsnap._digest(ledgers),
            ledgers=ledgers,
            benchmark={},
            quotes={
                "601298": {
                    "symbol": "601298",
                    "ts_code": "601298.SH",
                    "trade_date": "2026-12-21",
                    "price": 10.68,
                    "close": 10.68,
                    "change_pct": -1.2,
                    "quote_source": "tushare.daily",
                }
            },
            missing_quotes=(),
            daily_status="ok",
            daily_basic_status="ok",
        )
        with patch.object(bv, "_quote", return_value={
            "price": 10.68,
            "change_pct": -1.2,
            "quote_source": "tushare.daily",
            "trade_date": "2026-12-21",
        }):
            val = bv.value_snapshot(snapshot, resolve_code=lambda s: f"{s}.SH")

        row = val["real"]["positions"][0]
        self.assertEqual(row["name"], "青岛港")
        self.assertEqual(row["name_source"], "trade_history_fallback")
        self.assertEqual(val["real"]["missing_names"], [])


if __name__ == "__main__":
    unittest.main()
