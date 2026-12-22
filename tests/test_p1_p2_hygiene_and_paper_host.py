# -*- coding: utf-8 -*-
"""Regression tests for P1/P2 hygiene: PaperHost contract & risk_config active keys."""
import json
import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import paper_trading as pt


class PaperHostAndConfigTests(unittest.TestCase):
    def _sample_bindings(self):
        return {k: f"stub:{k}" for k in pt.PAPER_HOST_KEYS}

    def test_paper_host_accepts_exact_contract(self):
        bindings = self._sample_bindings()
        host = pt.PaperHost(**bindings)
        self.assertEqual(host["DATA_LOCK"], "stub:DATA_LOCK")
        self.assertEqual(host.get_realtime_quote, "stub:get_realtime_quote")
        self.assertIn("_calc_fees", host)
        self.assertEqual(host.get("nonexistent", "fb"), "fb")

    def test_paper_host_rejects_missing_or_extra_keys(self):
        bindings = self._sample_bindings()
        missing = dict(bindings)
        missing.pop("DATA_LOCK")
        with self.assertRaises(TypeError):
            pt.PaperHost(**missing)

        extra = dict(bindings)
        extra["UNEXPECTED_GLOBAL"] = 123
        with self.assertRaises(TypeError):
            pt.PaperHost(**extra)

    def test_risk_config_separates_active_and_reserved_keys(self):
        raw = json.loads((BASE / "risk_config.json").read_text(encoding="utf-8"))
        top_active = sorted(k for k in raw if not k.startswith("_"))
        self.assertEqual(
            top_active,
            [
                "bear_policy",
                "consecutive_loss_halt",
                "daily_circuit_breaker_pct",
                "min_lot_threshold",
                "single_trade_risk_pct",
            ],
        )
        self.assertIsInstance(raw.get("_reserved_unhonored_keys"), dict)
        self.assertIn("cooldown_policy", raw["_reserved_unhonored_keys"])


if __name__ == "__main__":
    unittest.main()
