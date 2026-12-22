"""Increase booking regression; temporary fixtures only, network forbidden."""
from unittest.mock import patch
import unittest
from test_real_full_dispatch import RealFullDispatchTests
import main as gl


class PositionIncreaseTests(RealFullDispatchTests):
    def seed(self):
        self.dispatch("position_add", self.buy())
        doc = self.read("positions.json")
        pos = doc["positions"][0]
        pos.update(entry_date="2020-01-02", added="2020-01-02",
                   hwm=13, atr_stop_loss=9, entry_reason="original")
        self.write("positions.json", doc)
        return dict(pos)

    def increase(self, **changes):
        params = {"cost": 11, "shares": 100,
                  "request_id": "fixture:increase:1"}
        params.update(changes)
        return params

    def test_increment_and_replay_and_conflict(self):
        old = self.seed()
        cash = self.read("account.json")["available_cash"]
        params = self.increase()
        result = self.dispatch("position_increase", params)
        fee = gl._calc_fees("600000", 11, 100, "buy")["total_fee"]
        debit = round(1100 + fee, 2)
        self.assertEqual(result["status"], "increased", result)
        self.assertEqual(result["shares"], 300)
        self.assertEqual(result["cost"],
                         round((old["cost"] * 200 + debit) / 300, 4))
        self.assertEqual(result["available_cash"], round(cash - debit, 2))
        positions = self.read("positions.json")["positions"]
        self.assertEqual(len(positions), 1)
        for key in ("entry_date", "added", "hwm", "entry_reason",
                    "stop_loss", "target"):
            self.assertEqual(positions[0][key], old[key])
        trades = self.read("trades.json")
        self.assertEqual(len(trades), 2)
        self.assertEqual(trades[-1]["shares"], 100)
        self.assertEqual(trades[-1]["price"], 11)
        self.assertEqual(trades[-1]["cash_debit"], debit)
        before = self.snapshot()
        self.assertEqual(self.dispatch("position_increase", params), result)
        self.assertEqual(self.snapshot(), before)
        params["shares"] = 200
        conflict = self.dispatch("position_increase", params)
        self.assertEqual(conflict["error_code"], "request_id_conflict")
        self.assertEqual(self.snapshot(), before)

    def test_invalid_inputs_do_not_write(self):
        self.seed()
        for changes in ({"shares": 0}, {"shares": -100}, {"shares": 1.5},
                        {"shares": True}, {"cost": 0}, {"cost": True},
                        {"stop_loss": 8},
                        {"target": 0}, {"request_id": None},
                        {"override_market": "true"}):
            with self.subTest(changes=changes):
                before = self.snapshot()
                result = self.dispatch("position_increase",
                                       self.increase(**changes))
                self.assertEqual(result["status"], "error", result)
                self.assertEqual(self.snapshot(), before)

    def test_nonfinite_rejected_by_dispatch_before_booking(self):
        import io
        import json
        from contextlib import redirect_stdout
        self.seed()
        before = self.snapshot()
        request = {"command": "position_increase", "symbol": "600000",
                   "params": self.increase(cost=float("inf"))}
        output = io.StringIO()
        with patch.object(gl.sys, "stdin", io.StringIO(json.dumps(request))), \
                redirect_stdout(output):
            gl.main()
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "error", result)
        self.assertEqual(self.snapshot(), before)
    def test_requires_existing_unique_position(self):
        before = self.snapshot()
        result = self.dispatch("position_increase", self.increase())
        self.assertEqual(result["error_code"], "increase_position_not_unique")
        self.assertEqual(self.snapshot(), before)
        self.seed()
        doc = self.read("positions.json")
        doc["positions"].append(dict(doc["positions"][0]))
        self.write("positions.json", doc)
        before = self.snapshot()
        result = self.dispatch("position_increase", self.increase())
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.snapshot(), before)

    def test_combined_budget_not_increment_budget(self):
        self.seed()
        account = self.read("account.json")
        account["total_capital"] = 15000
        self.write("account.json", account)
        # Increment risk ~205 <300; combined risk ~410 >300.
        result = self.dispatch("position_increase", self.increase())
        self.assertEqual(result["status"], "rejected", result)
        self.assertEqual(len(self.read("trades.json")), 1)
        self.assertEqual(self.read("positions.json")["positions"][0]["shares"], 200)

    def test_monthly_counts_merged_position_once(self):
        self.seed()
        account = self.read("account.json")
        account["total_capital"] = 7000
        self.write("account.json", account)
        params = self.increase(override_budget=True,
                               override_by="fixture",
                               override_reason="synthetic test")
        # Combined risk ~410 <=420. Adding old risk again would reject.
        result = self.dispatch("position_increase", params)
        self.assertEqual(result["status"], "increased", result)

    def test_monthly_cap_not_overridden(self):
        self.seed()
        account = self.read("account.json")
        account["total_capital"] = 6000
        self.write("account.json", account)
        result = self.dispatch("position_increase", self.increase(
            override_budget=True, override_by="fixture",
            override_reason="synthetic test"))
        self.assertEqual(result["status"], "rejected", result)
        self.assertIn("monthly_cap", result["calc"])
        self.assertEqual(len(self.read("trades.json")), 1)

    def test_failure_discards_all_staged_writes(self):
        self.seed()
        before = self.snapshot()
        with patch.object(gl, "save_account",
                          side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                gl.position_increase("600000", 11, 100,
                                     request_id="fixture:rollback:1")
        self.assertEqual(self.snapshot(), before)

    def test_add_still_refuses_existing_position(self):
        self.seed()
        before = self.snapshot()
        params = self.buy()
        params["request_id"] = "fixture:new:add"
        result = self.dispatch("position_add", params)
        self.assertEqual(result["status"], "exists")
        after = self.snapshot()
        self.assertEqual(after["positions.json"], before["positions.json"])
        self.assertEqual(after["trades.json"], before["trades.json"])


if __name__ == "__main__":
    unittest.main()