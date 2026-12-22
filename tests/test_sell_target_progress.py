"""Target fill attribution tests; temporary evidence and books only."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from filelock import FileLock

from sell_checker import _CHINA, _PLAN_FILES, read_sell_snapshot, review_exit_conditions
from sell_evidence_record import record_sell_evidence


class SellTargetProgressTests(unittest.TestCase):
    def test_booked_fills_count_once_against_the_plan_in_force(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            lock = FileLock(str(root / "fixture.lock"))
            start = datetime(2026, 12, 4, 9, 30, tzinfo=_CHINA)
            now = start + timedelta(hours=1)
            switch = now + timedelta(minutes=1)
            position = {"symbol": "600000", "status": "active", "position_id": "pos.real.fixture",
                        "shares": 300, "cost": 10.1}
            first_plan = {"domain": "real", "symbol": position["symbol"],
                          "position_id": position["position_id"],
                          "state": "confirmed", "version": 1, "hard_stop": 9.0,
                          "confirmation": "intraday", "target": 11.0,
                          "target_action": "reduce", "target_shares": 200,
                          "confirmed_at": start.isoformat(), "effective_at": start.isoformat()}
            second_plan = dict(first_plan, version=2, target_shares=100,
                               confirmed_at=switch.isoformat(), effective_at=switch.isoformat())
            (root / _PLAN_FILES["real"]).write_text(
                "".join(json.dumps(row) + "\n" for row in (first_plan, second_plan)), encoding="utf-8")

            def fill(event, observed):
                return {"action": "sell", "event_id": event, "symbol": position["symbol"],
                        "position_id": position["position_id"], "shares": 100, "price": 11.1,
                        "date": observed.date().isoformat(), "executed_at": observed.isoformat()}

            paths = {
                "positions.json": {"positions": [position]},
                "trades.json": [fill("evt.real.one", start + timedelta(minutes=10)),
                                fill("evt.real.two", start + timedelta(minutes=11))],
            }
            for name, value in paths.items():
                (root / name).write_text(json.dumps(value), encoding="utf-8")
            baseline = {name: (root / name).read_bytes()
                        for name in (*paths, _PLAN_FILES["real"])}

            def record(event, *, version=1, ref="fixture attribution"):
                return record_sell_evidence(
                    root, lock, symbol=position["symbol"], now=lambda: switch,
                    params={"confirm": True, "kind": "target_fill", "event_id": event,
                            "position_id": position["position_id"], "plan_version": version,
                            "evidence_ref": ref})

            def progress(stamp):
                snapshot = read_sell_snapshot(root, lock, domain="real",
                                              symbol=position["symbol"], as_of=stamp)
                self.assertEqual(snapshot["status"], "ok", snapshot)
                return review_exit_conditions(
                    snapshot["exit_plan"]["plan"], None, None, as_of=stamp,
                    max_quote_age_seconds=120, executions=snapshot["executions"],
                    target_fill_evidence=snapshot["target_fill_evidence"])["target"]["progress"]

            self.assertIsNone(progress(now)["executed_shares"])
            self.assertEqual(record("evt.real.one", version=2)["status"], "blocked")
            self.assertEqual(record("evt.real.one")["status"], "recorded")
            self.assertEqual(record("evt.real.one")["status"], "already_recorded")
            self.assertEqual(record("evt.real.one", ref="other reference")["status"], "conflict")
            partial = progress(now)
            self.assertEqual(partial["status"], "attribution_unverified")
            self.assertEqual(partial["verified_attributed_shares"], 100)
            self.assertIsNone(partial["remaining_shares"])
            self.assertEqual(record("evt.real.two")["status"], "recorded")
            self.assertEqual(progress(now), {"status": "complete", "executed_shares": 200,
                                             "remaining_shares": 0})
            self.assertEqual(progress(switch), {"status": "no_attributed_sales", "executed_shares": 0,
                                                "remaining_shares": 100})
            self.assertEqual({name: (root / name).read_bytes() for name in baseline}, baseline)