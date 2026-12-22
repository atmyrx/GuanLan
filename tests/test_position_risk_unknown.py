"""Unknown risk monitoring contracts; synthetic scan inputs, no ledger IO."""
import unittest
import test_scan_position_coverage as coverage


class PositionRiskUnknownTests(unittest.TestCase):
    def scan(self, **risk):
        position = {
            "symbol": "600000", "name": "TEST", "status": "active",
            "shares": 100, "cost": 10,
        }
        position.update(risk)
        fixture = coverage.ScanPositionCoverage()
        self.addCleanup(fixture.doCleanups)
        ns, _ = fixture.namespace([position])
        result = ns["scan_anomalies_enhanced"]()
        return [a for a in result.get("anomalies", [])
                if a.get("position") and a.get("code") == "600000"]

    def assert_unknown_alert(self, alerts):
        self.assertTrue(any(
            "风控参数缺失" in a.get("anomaly_types", [])
            and a.get("severity") in ("high", "critical")
            for a in alerts), alerts)

    def test_missing_and_null_risk_fields_are_explicit_unknown(self):
        for risk in ({}, {"stop_loss": None, "target": None}):
            with self.subTest(risk=risk):
                alerts = self.scan(**risk)
                self.assert_unknown_alert(alerts)
                self.assertFalse(any(
                    "触发目标" in a.get("anomaly_types", [])
                    or "触发止损" in a.get("anomaly_types", [])
                    for a in alerts), alerts)

    def test_known_stop_still_triggers_when_target_unknown(self):
        alerts = self.scan(stop_loss=9, target=None)
        self.assert_unknown_alert(alerts)
        self.assertTrue(any(
            "触发止损" in a.get("anomaly_types", [])
            and a.get("severity") == "critical"
            for a in alerts), alerts)

    def test_zero_target_is_not_a_profit_trigger(self):
        alerts = self.scan(stop_loss=8, target=0)
        self.assert_unknown_alert(alerts)
        self.assertFalse(any(
            "触发目标" in a.get("anomaly_types", [])
            for a in alerts), alerts)


if __name__ == "__main__":
    unittest.main()