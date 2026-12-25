# -*- coding: utf-8 -*-
"""Unit tests for routine_worker.py (GL-SCHEDULER, isolated temp dirs, zero network)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import routine_worker as rw


class TestRoutineWorker(unittest.TestCase):
    def test_weekend_and_cached_trade_cal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sat = rw.check_trading_day(root, "2026-12-26")
            self.assertFalse(sat["is_trading_day"])
            self.assertTrue(sat["verified"])
            self.assertEqual(sat["source"], "weekend")

            calls = []

            def fake_api(name, params, fields):
                calls.append((name, params))
                return {"fields": ["cal_date", "is_open"], "items": [["20261001", 0]]}

            hol = rw.check_trading_day(root, "2026-10-01", api_fn=fake_api, now_ts=1000.0)
            self.assertFalse(hol["is_trading_day"])
            self.assertTrue(hol["verified"])
            self.assertEqual(hol["source"], "tushare.trade_cal")
            self.assertEqual(len(calls), 1)

            # Second call hits cache
            hol2 = rw.check_trading_day(root, "2026-10-01", api_fn=fake_api, now_ts=1060.0)
            self.assertFalse(hol2["is_trading_day"])
            self.assertEqual(hol2["source"], "trade_cal_cache")
            self.assertEqual(len(calls), 1)

    def test_funnel_preheat_skips_holiday_and_already_ready(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cmds = []

            def fake_cmd(r, payload, timeout_s=60):
                cmds.append(payload["command"])
                if payload["command"] == "pool_show":
                    return {"status": "success", "result": {"usable_for_selection": True, "requires_rebuild": False, "trade_date": "20261225", "left_pool": {"status": "ok"}}}
                return {"status": "success", "result": {"status": "running"}}

            r_hol = rw.run_funnel_preheat(
                root, "2026-10-01",
                cal_fn=lambda r, d: {"is_trading_day": False, "verified": True, "source": "mock"},
                cmd_fn=fake_cmd,
            )
            self.assertEqual(r_hol["status"], "skipped_holiday")
            self.assertEqual(cmds, [])

            r_ready = rw.run_funnel_preheat(
                root, "2026-12-25",
                cal_fn=lambda r, d: {"is_trading_day": True, "verified": True, "source": "mock"},
                cmd_fn=fake_cmd,
            )
            self.assertEqual(r_ready["status"], "already_ready")
            self.assertEqual(cmds, ["pool_show"])

            def fake_cmd_missing(r, payload, timeout_s=60):
                cmds.append(payload["command"])
                if payload["command"] == "pool_show":
                    return {"status": "success", "result": {"usable_for_selection": False, "trade_date": "20261224"}}
                return {"status": "success", "result": {"status": "running"}}

            r_run = rw.run_funnel_preheat(
                root, "2026-12-25",
                cal_fn=lambda r, d: {"is_trading_day": True, "verified": True, "source": "mock"},
                cmd_fn=fake_cmd_missing,
            )
            self.assertEqual(r_run["status"], "ok")
            self.assertIn("funnel_daily", cmds)

    def test_prepare_blind_eval_auto_seals_when_empty(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = {"count": 0, "actions": []}

            def fake_blind(params):
                act = params["action"]
                state["actions"].append(act)
                if act == "list_pending":
                    return {"status": "ok", "active_count": state["count"]}
                if act == "seal_from_pool":
                    state["count"] = 2
                    return {"status": "ok", "sealed_count": 2}
                return {"status": "ok"}

            res = rw.prepare_blind_eval(
                root, "2026-12-25",
                cal_fn=lambda r, d: {"is_trading_day": True, "verified": True, "source": "mock"},
                blind_fn=fake_blind,
            )
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["active_count"], 2)
            self.assertTrue(res["sealed_attempted"])
            self.assertEqual(state["actions"], ["list_pending", "seal_from_pool", "list_pending"])


if __name__ == "__main__":
    unittest.main()
