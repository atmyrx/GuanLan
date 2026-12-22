import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from filelock import FileLock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sell_checker import evaluate_market_snapshot, read_sell_snapshot, review_exit_conditions
from sell_evidence_record import record_sell_evidence
from sell_execution_evidence import broker_availability, dividend_tax_estimate, parse_sina_depth
from sell_exit_plan import confirm_exit_plan
from sell_review_evidence import recent_flows, screen_review


NOW = datetime.fromisoformat("2026-12-04T10:05:05+08:00")
POSITION = {"domain": "real", "symbol": "600000", "position_id": "pos.real.fixture",
            "status": "active", "shares": 200, "cost": 10.50}


class SellExtendedEvidence(unittest.TestCase):
    def test_fresh_book_and_broker_quantity_are_execution_references_only(self):
        fields = [""] * 32
        for side, start, prices in (
            ("bid", 10, (9.88, 9.87, 9.86, 9.85, 9.84)),
            ("ask", 20, (9.90, 9.91, 9.92, 9.93, 9.94)),
        ):
            for i, price in enumerate(prices):
                fields[start + 2 * i] = str(100 if side == "bid" else 200)
                fields[start + 2 * i + 1] = str(price)
        fields[30:] = ["2026-12-04", "10:05:00"]
        depth = parse_sina_depth(fields)
        self.assertEqual(depth["status"], "ok")
        self.assertEqual(depth["spread"], 0.02)
        self.assertEqual(depth["quantity_unit"], "provider_native_unverified")

        receipt = dict(POSITION, source="broker_snapshot", sellable_shares=100,
                       observed_at=NOW.isoformat(), evidence_ref="fixture broker observation")
        self.assertEqual(broker_availability(POSITION, receipt, as_of=NOW)["broker_sellable_shares"], 100)
        self.assertIsNone(broker_availability(
            POSITION, receipt, as_of=NOW + timedelta(minutes=3),
        )["broker_sellable_shares"])
        snapshot = {"status": "ok", "position": POSITION, "broker_evidence": {"rows": [receipt]}}
        calendar = {"status": "ok", "exchange": "SSE", "flags": {NOW.date(): True}}
        quote = {"代码": "600000", "最新价": 9.89, "source": "sina",
                 "时间戳": depth["source_timestamp"], "depth": depth}
        result = evaluate_market_snapshot(snapshot, quote, calendar, as_of=NOW,
                                          fee_fn=lambda *args: {"total_fee": 5})
        self.assertEqual(result["execution"]["reference_price"], 9.88)
        self.assertEqual(result["execution"]["broker_sellable_shares"], 100)
        self.assertEqual(result["proceeds_estimate"]["net"], 983)
        self.assertFalse(result["strategy_signal"]["hard_trigger_confirmed"])

    def test_dividend_tax_uses_entitled_fifo_lots_and_needs_full_reconciliation(self):
        lot = {"remaining_shares": 100, "acquired_on": "2026-09-10",
               "dividends": [{
                   "record_date": "2026-10-20", "gross_per_share_cny": "0.80",
                   "rate_10_from": "2026-10-11", "exempt_from": "2027-09-11",
                   "evidence_ref": "fixture dividend entitlement",
               }]}
        new_lot = {"remaining_shares": 100, "acquired_on": "2026-11-10", "dividends": []}
        evidence = dict(POSITION, source="broker_reconciled_fifo",
                        as_of_sale_date=NOW.date().isoformat(), lots=[lot, new_lot])
        estimated = dividend_tax_estimate(POSITION, evidence, sale_date=NOW.date(), shares=150)
        self.assertEqual(estimated["status"], "estimate")
        self.assertEqual(estimated["estimated_tax_cny"], 8.0)
        missing = dividend_tax_estimate(
            POSITION, dict(evidence, lots=[lot]), sale_date=NOW.date(), shares=50,
        )
        self.assertEqual(missing["status"], "unavailable")

    def test_trigger_survives_plan_revision_without_rejudging_old_quote(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            lock = FileLock(str(root / "fixture.lock"))
            positions = json.dumps({"positions": [POSITION]})
            (root / "positions.json").write_text(positions, encoding="utf-8")
            (root / "trades.json").write_text("[]", encoding="utf-8")
            params = {"position_id": POSITION["position_id"], "expected_version": 0,
                      "thesis": "fixture thesis", "invalidation": "fixture evidence",
                      "hard_stop": 10.0, "confirmation": "intraday"}
            first = confirm_exit_plan(root, lock, domain="real", symbol="600000",
                                      params=params, now=lambda: NOW - timedelta(minutes=10))
            self.assertEqual(first["status"], "confirmed")
            observation = {
                "confirm": True, "kind": "hard_trigger", "domain": "real",
                "position_id": POSITION["position_id"], "plan_version": 1,
                "observed_at": (NOW - timedelta(minutes=5)).isoformat(),
                "observation_kind": "intraday", "price": 9.95, "evidence_ref": "fixture quote",
            }
            saved = record_sell_evidence(root, lock, symbol="600000",
                                         params=observation, now=lambda: NOW)
            self.assertEqual(saved["status"], "recorded")
            next_stamp = NOW + timedelta(minutes=1)
            next_plan = confirm_exit_plan(
                root, lock, domain="real", symbol="600000",
                params=dict(params, expected_version=1, hard_stop=9.8), now=lambda: next_stamp,
            )
            self.assertEqual(next_plan["plan"]["version"], 2)
            snapshot = read_sell_snapshot(root, lock, domain="real", symbol="600000", as_of=next_stamp)
            result = evaluate_market_snapshot(snapshot, None, {}, as_of=next_stamp)
            self.assertFalse(result["strategy_signal"]["hard_trigger_confirmed"])
            history = result["confirmed_trigger_history"]["observations"]
            self.assertEqual(len(history), 1)
            self.assertEqual((history[0]["plan_version"], history[0]["observed_price"]), (1, 9.95))
            self.assertEqual((root / "positions.json").read_text(encoding="utf-8"), positions)
            self.assertEqual((root / "trades.json").read_text(encoding="utf-8"), "[]")

    def test_structure_and_target_are_separate_from_a_fill(self):
        plan = {"effective_at": (NOW - timedelta(days=1)).isoformat(),
                "structure_review": "Fixture structure", "structure_price": 10,
                "target": 11, "target_action": "reduce", "target_shares": 100,
                "catalyst_review_date": NOW.date().isoformat()}
        quote = {"kind": "intraday", "price": 11.1, "observed_at": NOW.isoformat()}
        review = review_exit_conditions(plan, quote, None, as_of=NOW,
                                        max_quote_age_seconds=120,
                                        executions={"recorded_sell_shares": 100})
        self.assertEqual(review["structure"]["status"], "awaiting_close")
        self.assertEqual(review["target"]["status"], "target_reached_review")
        self.assertEqual(review["target"]["action_state"], "review_prior_fills_before_reducing")
        self.assertEqual(review["catalyst_date"]["status"], "review_due")

    def test_overheat_and_missing_flow_are_not_financial_failure_or_zero(self):
        evidence = screen_review(lambda _: {
            "Q2_能赚钱": {"state": "PASS"}, "Q5_安全垫": {"state": "PASS"},
            "Q1_趋势向上": {"pass": None, "state": "UNKNOWN"},
            "rejected_by": ["RSI6=72>65超买"],
        }, "600000", observed_at=NOW.isoformat())
        self.assertEqual(evidence["profitability"]["state"], "PASS")
        self.assertEqual(evidence["trend"]["state"], "UNKNOWN")
        self.assertEqual(len(evidence["entry_overheat_only"]), 1)

        flow = recent_flows(lambda symbol: {
            "symbol": symbol, "_source": "Tushare",
            "flow_definition": "large_plus_extra_large_net",
            "recent_flow": [{"日期": "2026-12-03", "主力净流入": 0, "主动买卖净流入": None}],
        }, "600000", today=date(2026, 12, 4), include_today=False)
        self.assertEqual(flow["status"], "partial")
        self.assertEqual(flow["rows"][0]["large_plus_extra_large_net"], 0)
        self.assertIsNone(flow["rows"][0]["active_order_net"])


if __name__ == "__main__":
    unittest.main()