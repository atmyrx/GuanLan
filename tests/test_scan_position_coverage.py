"""Position monitoring must not depend on a nonempty watchlist."""
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pandas as pd
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class ScanPositionCoverage(unittest.TestCase):
    def namespace(self, positions):
        fixed_clock = datetime(2026, 12, 22, 10, 0, 5, tzinfo=timezone(timedelta(hours=8)))
        spot = Mock(return_value=pd.DataFrame([{
            "代码": "600000", "名称": "TEST", "最新价": 8.5,
            "涨跌幅": -1, "最高": 9, "昨收": 9,
            "量比": 1, "换手率": 1, "流通市值": 100000,
            "时间戳": "2026-12-22 10:00:00",
        }]))
        import tempfile
        from filelock import FileLock
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cooldown_path = Path(tmp.name) / "alert_cooldowns.json"
        cooldown_patch = patch("alert_cooldowns.ALERT_COOLDOWNS_PATH", cooldown_path)
        cooldown_patch.start()
        self.addCleanup(cooldown_patch.stop)
        clock_patch = patch("gl_index_basis._clock", return_value=fixed_clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        ns = {
            "PLUGIN_DIR": tmp.name, "DATA_LOCK": FileLock(str(Path(tmp.name) / "fixture.lock")),
            "os": SimpleNamespace(environ={"GUANLAN_EXIT_PLAN_MONITOR_ENABLED": "0"}),
            "datetime": datetime, "pd": pd,
            "read_watchlist": lambda: [],
            "read_positions": lambda: [dict(p) for p in positions],
            "_get_spot_data": spot,
            "get_hs300_change": lambda: 0,
            "_host": lambda: SimpleNamespace(index_realtime=lambda codes: {
                "status": "ok",
                "coverage_complete": True,
                "all_today": True,
                "indices": [{
                    "code": "sh000300",
                    "is_today": True,
                    "source": "tencent",
                    "source_timestamp": "2026-12-22T10:00:00+08:00",
                    "pct_chg": 0.0,
                    "price": 4000.0,
                    "prev_close": 4000.0,
                }],
            }),
            "_tencent_batch_quotes": Mock(
                side_effect=AssertionError("unexpected quote fallback")),
            "get_kline_with_indicators": lambda *a, **k: {},
            "_get_daily_basic": lambda *a: {},
            "get_capital_flow": lambda *a: {},
            "_max_severity": lambda a, b: b,
            "log": lambda *a: None,
        }
        functions_from(BASE / "gl_monitoring.py", ["scan_anomalies_enhanced"], ns)
        return ns, spot

    def test_empty_watchlist_still_monitors_active_position(self):
        ns, spot = self.namespace([{
            "symbol": "600000", "name": "TEST", "status": "active",
            "shares": 100, "cost": 10, "stop_loss": 9, "target": 12,
        }])
        result = ns["scan_anomalies_enhanced"]()
        alerts = [a for a in result.get("anomalies", [])
                  if a.get("position") and a.get("code") == "600000"]
        self.assertEqual(len(alerts), 1, result)
        self.assertIn("触发止损", alerts[0]["anomaly_types"])
        self.assertEqual(alerts[0]["severity"], "critical")
        spot.assert_called_once()

    def test_same_symbol_keeps_watchlist_and_holding_events_separate(self):
        from alert_cooldowns import position_scope

        holding = {"symbol": "600000", "name": "TEST", "status": "active",
                   "shares": 100, "cost": 10, "stop_loss": 9,
                   "position_id": "fixture.scan", "risk_version": 2}
        ns, spot = self.namespace([holding])
        ns["read_watchlist"] = lambda: [{"code": "600000", "name": "TEST"}]
        weights = {"normal": 0, "medium": 1, "high": 2, "critical": 3}
        ns["_max_severity"] = lambda a, b: max((a, b), key=weights.__getitem__)
        spot.return_value = spot.return_value.assign(涨跌幅=-8.5)
        result = ns["scan_anomalies_enhanced"]()
        watched, position = result["anomalies"]
        self.assertIn("独立走势", watched["anomaly_types"])
        watch_event, = watched["delivery_events"]
        self.assertEqual((watch_event["domain"], watch_event["kind"], watch_event["severity"]),
                         ("watchlist", "涨跌停逼近", "critical"))
        self.assertIsNone(watch_event["scope"])
        events = {event["kind"]: event for event in position["delivery_events"]}
        self.assertEqual(set(events), {"风控参数缺失", "触发止损"})
        self.assertEqual(events["风控参数缺失"]["severity"], "high")
        stop = events["触发止损"]
        self.assertEqual((stop["domain"], stop["severity"]), ("position", "critical"))
        self.assertEqual(stop["scope"], position_scope(holding))
        self.assertNotEqual(stop["event_id"], watch_event["event_id"])

    def test_empty_watchlist_and_no_positions_skips_quotes(self):
        ns, spot = self.namespace([])
        result = ns["scan_anomalies_enhanced"]()
        self.assertEqual(result["anomalies"], [])
        spot.assert_not_called()

    def test_paper_only_uses_same_snapshot_without_real_alerts_or_booking(self):
        import json
        ns, spot = self.namespace([])
        spot.return_value = spot.return_value.drop(columns=["时间戳"])
        path = Path(ns["PLUGIN_DIR"]) / "paper_positions.json"
        path.write_text(json.dumps({"positions": [{
            "symbol": "600000", "status": "active", "stop_loss": 9,
            "target": 12, "pending_action": {"type": "sell"}}]}), encoding="utf-8")
        before = path.read_bytes()
        result = ns["scan_anomalies_enhanced"]()
        spot.assert_called_once()
        self.assertEqual((result["total"], result["anomalies"]), (0, []))
        alert, = result["paper_anomalies"]
        self.assertIsNone(alert["price"])
        self.assertIn("监控数据不足", alert["anomaly_types"])
        self.assertNotIn("触发止损", alert["anomaly_types"])
        self.assertIn("已有顺延待处理", alert["anomaly_types"])
        self.assertFalse(alert["freshness_verified"])
        self.assertEqual(result["paper_monitor"]["source_timestamp_missing"], ["600000"])
        self.assertEqual(path.read_bytes(), before)

        spot.return_value = pd.concat([spot.return_value, spot.return_value])
        result = ns["scan_anomalies_enhanced"]()
        alert, = result["paper_anomalies"]
        self.assertIsNone(alert["price"])
        self.assertNotIn("触发止损", alert["anomaly_types"])
        self.assertEqual(result["paper_monitor"]["unknown_symbols"], ["600000"])

if __name__ == "__main__":
    unittest.main()