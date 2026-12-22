# -*- coding: utf-8 -*-
"""Batch 12 isolated tests: exit-plan monitoring closure & single source of truth."""
import importlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
from filelock import FileLock

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from test_pr_regressions import functions_from  # noqa: E402

CHINA = timezone(timedelta(hours=8))


class Batch12MonitoringClosureTests(unittest.TestCase):
    def test_t1_effective_plan_hard_stop_deterioration_breaks_cooldown(self):
        import alert_cooldowns as ac

        now = datetime(2026, 12, 21, 10, 0, 0, tzinfo=CHINA)
        sent_at = datetime(2026, 12, 21, 9, 40, 0, tzinfo=CHINA).isoformat()
        event = {
            "event_id": "alert.v2.test-stop",
            "domain": "position",
            "symbol": "601298",
            "kind": "触及计划止损线（待核价）",
            "severity": "critical",
            "scope": ["pos.1", "2026-12-01", 1, 9.94, 10.7],
            "price": 10.10,
        }
        # > 1% deterioration (10.25 -> 10.10 = 1.46%) must escalate
        ledger = {
            event["event_id"] + "|email": {
                "delivery_status": "delivered",
                "sent_at": sent_at,
                "last_price": 10.25,
            }
        }
        self.assertEqual(ac._channel_decision(event, "email", ledger, now), "send")

        # <= 1% deterioration (10.25 -> 10.20 = 0.49%) stays in cooldown
        event_small = dict(event, price=10.20)
        self.assertEqual(ac._channel_decision(event_small, "email", ledger, now), "cooldown")

    def test_t2_monitoring_basis_and_scope_expose_structure_and_catalyst(self):
        import exit_plan_monitor as epm

        as_of = datetime(2026, 12, 21, 9, 40, 0, tzinfo=CHINA)
        pos = {
            "symbol": "603565",
            "position_id": "pos.real.zggw",
            "status": "active",
            "entry_date": "2026-12-09",
            "risk_version": 1,
            "stop_loss": 12.20,
            "target": 13.30,
        }
        plan_v1 = {
            "domain": "real",
            "symbol": "603565",
            "position_id": "pos.real.zggw",
            "state": "confirmed",
            "version": 1,
            "confirmed_at": "2026-12-18T09:20:00+08:00",
            "effective_at": "2026-12-18T09:20:00+08:00",
            "hard_stop": 12.20,
            "target": 13.30,
            "target_action": "review",
            "confirmation": "intraday",
            "structure_price": 12.60,
            "structure_review": "盘中失守12.60且放量走弱复核",
            "catalyst_review_date": "2026-12-18",
        }
        basis_v1 = epm.monitoring_basis(pos, {"status": "ok", "rows": [plan_v1]}, domain="real", as_of=as_of)
        self.assertEqual(basis_v1["status"], "effective_plan")
        self.assertEqual(basis_v1["structure_price"], 12.60)
        self.assertEqual(basis_v1["structure_review"], "盘中失守12.60且放量走弱复核")
        self.assertEqual(basis_v1["catalyst_review_date"], "2026-12-18")
        self.assertEqual(epm.observed_structure_kind(basis_v1), "触及计划结构位（待复核）")

        plan_v2 = dict(plan_v1, version=2, confirmed_at="2026-12-19T09:20:00+08:00",
                       effective_at="2026-12-19T09:20:00+08:00", structure_price=12.75)
        basis_v2 = epm.monitoring_basis(pos, {"status": "ok", "rows": [plan_v1, plan_v2]}, domain="real", as_of=as_of)
        self.assertNotEqual(epm.monitoring_scope(pos, basis_v1), epm.monitoring_scope(pos, basis_v2))

    def test_t3_scan_triggers_structure_alert_marks_catalyst_and_writes_health(self):
        import alert_cooldowns as ac

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pos = {
                "symbol": "603565",
                "name": "中谷物流",
                "position_id": "pos.real.zggw",
                "status": "active",
                "shares": 300,
                "cost": 12.75,
                "stop_loss": 12.20,
                "target": 13.30,
                "entry_date": "2026-12-09",
                "risk_version": 1,
            }
            plan = {
                "domain": "real",
                "symbol": "603565",
                "position_id": "pos.real.zggw",
                "state": "confirmed",
                "version": 3,
                "confirmed_at": "2026-12-18T09:26:00+08:00",
                "effective_at": "2026-12-18T09:26:00+08:00",
                "hard_stop": 12.20,
                "target": 13.30,
                "target_action": "review",
                "confirmation": "intraday",
                "structure_price": 12.60,
                "structure_review": "跌破12.60复核",
                "catalyst_review_date": "2026-12-18",
            }
            (tmp_path / "real_exit_plans.jsonl").write_text(
                json.dumps(plan, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            now_fixed = datetime(2026, 12, 21, 9, 45, 0, tzinfo=CHINA)
            # 12.59 is <= 12.60 structure_price, yet > 3% above 12.20 hard_stop (3.197%)
            spot_df = pd.DataFrame([{
                "代码": "603565", "名称": "中谷物流", "最新价": 12.59,
                "涨跌幅": -1.5, "最高": 12.80, "昨收": 12.78,
                "量比": 1.2, "换手率": 1.0, "流通市值": 2e10,
                "时间戳": "20261221094430", "source": "tencent",
            }])
            cooldown_path = tmp_path / "alert_cooldowns.json"
            ns = {
                "PLUGIN_DIR": tmp,
                "DATA_LOCK": FileLock(str(tmp_path / "fixture.lock")),
                "os": SimpleNamespace(environ={"GUANLAN_EXIT_PLAN_MONITOR_ENABLED": "1"}),
                "datetime": datetime,
                "pd": pd,
                "read_watchlist": lambda: [],
                "read_positions": lambda: [dict(pos)],
                "_get_spot_data": Mock(return_value=spot_df),
                "get_hs300_change": lambda: 0,
                "_tencent_batch_quotes": Mock(side_effect=AssertionError("unexpected fallback")),
                "get_kline_with_indicators": lambda *a, **k: {},
                "_get_daily_basic": lambda *a: {},
                "get_capital_flow": lambda *a: {},
                "_max_severity": lambda a, b: max((a, b), key={"normal": 0, "medium": 1, "high": 2, "critical": 3}.__getitem__),
                "log": lambda *a: None,
            }
            functions_from(BASE / "gl_monitoring.py", ["scan_anomalies_enhanced"], ns)
            with patch("alert_cooldowns.ALERT_COOLDOWNS_PATH", cooldown_path), \
                 patch("alert_cooldowns.alert_now", return_value=now_fixed), \
                 patch("gl_index_basis._clock", return_value=now_fixed), \
                 patch("paper_monitor.active_snapshot", return_value=([], {})):
                res = ns["scan_anomalies_enhanced"]()

            pos_alerts = [a for a in res["anomalies"] if a.get("position") and a["code"] == "603565"]
            self.assertEqual(len(pos_alerts), 1, res)
            alert = pos_alerts[0]
            self.assertIn("触及计划结构位（待复核）", alert["anomaly_types"])
            self.assertNotIn("接近止损", alert["anomaly_types"])
            self.assertEqual(alert["severity"], "high")
            # Delivery event contains structure alert only, never catalyst due spam
            kinds = {e["kind"] for e in alert["delivery_events"]}
            self.assertEqual(kinds, {"触及计划结构位（待复核）"})
            # position_monitoring records catalyst_due=True
            pm = res["position_monitoring"][0]
            self.assertTrue(pm["catalyst_due"])
            self.assertEqual(pm["structure_price"], 12.60)
            # Read-only health snapshot created
            health_file = tmp_path / "logs" / "last_scan_health.json"
            self.assertTrue(health_file.is_file())
            health = json.loads(health_file.read_text(encoding="utf-8"))
            self.assertEqual(health["active_positions_count"], 1)
            self.assertEqual(health["position_monitoring"][0]["catalyst_due"], True)

    def test_t4_portfolio_summary_and_risk_gate_use_effective_plan(self):
        import main as gl_main

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pos = {
                "symbol": "601298",
                "name": "青岛港",
                "position_id": "pos.real.qdg",
                "status": "active",
                "shares": 100,
                "cost": 10.00,
                "stop_loss": 9.94,
                "target": 10.70,
                "entry_date": "2026-12-01",
            }
            plan = {
                "domain": "real",
                "symbol": "601298",
                "position_id": "pos.real.qdg",
                "state": "confirmed",
                "version": 3,
                "confirmed_at": "2026-12-18T08:49:00+08:00",
                "effective_at": "2026-12-18T08:49:00+08:00",
                "hard_stop": 10.27,
                "target": 10.70,
                "target_action": "review",
                "confirmation": "intraday",
                "structure_price": 10.46,
                "structure_review": "MA10结构位",
                "catalyst_review_date": "2026-12-18",
            }
            plan_file = tmp_path / "real_exit_plans.jsonl"
            plan_file.write_text(json.dumps(plan, ensure_ascii=False) + "\n", encoding="utf-8")
            now_fixed = datetime(2026, 12, 21, 10, 0, 0, tzinfo=CHINA)
            cfg = {
                "single_trade_risk_pct": 0.02,
                "monthly_risk_cap_pct": 0.06,
                "max_position_pct": 0.50,
            }
            with patch.dict(os.environ, {"GUANLAN_EXIT_PLAN_MONITOR_ENABLED": "1"}), \
                 patch.object(gl_main, "PLUGIN_DIR", tmp), \
                 patch.object(gl_main, "read_positions", return_value=[dict(pos)]), \
                 patch.object(gl_main, "read_account", return_value={"total_capital": 25000.0, "available_cash": 10000.0}), \
                 patch.object(gl_main, "_sina_batch_quotes", return_value=[{"代码": "601298", "最新价": 10.80, "涨跌幅": 0.5, "时间戳": "2026-12-21 09:59:50", "source": "sina"}]), \
                 patch.object(gl_main, "_calc_atr_trailing_stop", side_effect=lambda sym, s, p: s), \
                 patch.object(gl_main, "_market_factor", return_value=(1.0, "多头排列", {})), \
                 patch("alert_cooldowns.alert_now", return_value=now_fixed):
                summary = gl_main.portfolio_summary()
                row = summary["positions"][0]
                self.assertEqual(row["effective_stop"], 10.27)
                self.assertEqual(row["stop_loss"], 10.27)
                self.assertEqual(row["ledger_stop_loss"], 9.94)
                self.assertEqual(row["plan_version"], 3)
                self.assertEqual(row["structure_price"], 10.46)
                self.assertTrue(row["catalyst_due"])
                self.assertEqual(row["monitoring_basis_status"], "effective_plan")

                # Because effective hard_stop (10.27) > cost (10.00), open risk of 601298 should be 0
                gate_ok = gl_main._risk_gate_check("600062", 14.0, 100, 13.0, cfg)
                self.assertIsNone(gate_ok)

                # Unavailable plan source must fail-closed on real ledger risk gate
                plan_file.write_text("{corrupt json\n", encoding="utf-8")
                gate_bad = gl_main._risk_gate_check("600062", 14.0, 100, 13.0, cfg)
                self.assertEqual(gate_bad.get("status"), "rejected")
                self.assertEqual(gate_bad.get("gate"), "open_risk_unknown")


if __name__ == "__main__":
    unittest.main()
