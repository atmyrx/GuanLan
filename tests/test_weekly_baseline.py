"""Weekly sampling with synthetic prior-session universe, calendar and cash."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from filelock import FileLock
from weekly_baseline import draw, propose


class WeeklyBaselineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.day = date(2026, 11, 24)  # synthetic Tuesday after closed Monday
        self.prior = date(2026, 11, 20)
        self.rows = [{"ts_code": "%06d.SZ" % i, "circ_mv": i * 100}
                     for i in range(1, 10)]
        self.profiles = {r["ts_code"]: {"name": "TEST", "list_date": "20200101"}
                         for r in self.rows}
        self.params = {"selected_symbols": [], "ticket_budget": 1005,
                       "stop_pct": .05, "target_pct": .1}
        data = self.root / "market_data"
        data.mkdir()
        (data / "daily_basic_20261120.json").write_text(json.dumps({
            "_meta": {"trade_date": "20261120"}, "fields": ["ts_code", "circ_mv"],
            "items": [[r["ts_code"], r["circ_mv"]] for r in self.rows]}))
        (self.root / "paper_positions.json").write_text('{"positions":[]}')
        (self.root / "paper_account.json").write_text('{"available_cash":3015}')
        self.host = {
            "DATA_LOCK": FileLock(str(self.root / "fixture.lock")),
            "_tushare_api": self.api,
            "_calc_fees": lambda *a: {"total_fee": 5},
            "get_realtime_quote": Mock(side_effect=lambda s: {"代码": s, "最新价": 10}),
        }
        self.check = Mock(return_value=None)

    def api(self, name, params, fields):
        if name == "stock_basic":
            return {"fields": fields.split(","), "items": [
                [sym, p["name"], p["list_date"]] for sym, p in self.profiles.items()]}
        self.assertEqual(name, "trade_cal")
        d = datetime.strptime(params["start_date"], "%Y%m%d").date()
        end = datetime.strptime(params["end_date"], "%Y%m%d").date()
        items = []
        while d <= end:
            items.append([d.strftime("%Y%m%d"), int(d.weekday() < 5 and d != date(2026, 11, 23))])
            d += timedelta(days=1)
        return {"fields": ["cal_date", "is_open"], "items": items}

    def call(self, hour=10, minute=0, **changes):
        stamp = datetime.combine(self.day, datetime.min.time(),
                                 tzinfo=timezone(timedelta(hours=8))).replace(hour=hour, minute=minute)
        return propose(self.root, dict(self.params, **changes), self.host, self.check, now=stamp)

    def test_reproducible_under_reordering_and_exclusions(self):
        self.profiles["000001.SZ"]["name"] = "*ST TEST"
        self.profiles["000002.SZ"]["list_date"] = "20261101"
        excluded = {"000003"}
        rows = self.rows + [{"ts_code": "920001.BJ", "circ_mv": 10}]
        def run(rs):
            return draw(rs, self.profiles, excluded, sample_day=self.day, source_day=self.prior)
        result = run(rows)
        self.assertEqual(result, run(list(reversed(rows))))
        self.assertEqual(result["eligible_before_live_checks"], 6)
        picked = [s for bucket in result["strata"] for s in bucket["draw_order"]]
        self.assertEqual(len(set(picked)), 6)
        self.assertTrue(set(picked).isdisjoint(excluded | {"000001","000002","920001"}))

    def test_risk_markers_are_not_arbitrary_st_substrings(self):
        names = ["TEST", "BEST科技", "ST示例", " *st示例 ", "SST示例",
                 "S*ST示例", "退市示例", "示例退", "普通股份"]
        for row, name in zip(self.rows, names):
            self.profiles[row["ts_code"]]["name"] = name
        result = draw(self.rows, self.profiles, set(),
                      sample_day=self.day, source_day=self.prior)
        self.assertEqual(result["eligible_before_live_checks"], 3)
        self.assertEqual(result["excluded"]["special_treatment_or_delisting"], 6)
        drawn = {symbol for layer in result["strata"] for symbol in layer["draw_order"]}
        self.assertEqual(drawn, {"000001", "000002", "000009"})
    def test_holiday_roll_and_no_writes_or_preopen_orders(self):
        before = {p.name: p.read_bytes() for p in self.root.glob("paper*.json")}
        self.assertEqual(self.call(9,25)["status"], "blocked")
        self.assertEqual(self.call(9,26)["status"], "preview")
        self.host["get_realtime_quote"].assert_not_called()
        result = self.call()
        self.assertEqual(result["status"], "ready_for_recheck")
        self.assertEqual(result["source_day"], self.prior.isoformat())
        self.assertEqual(len(result["proposals"]), 3)
        self.assertTrue(all(p["estimated_cash"] == 1005 for p in result["proposals"]))
        self.assertEqual({p.name: p.read_bytes() for p in self.root.glob("paper*.json")}, before)
        self.assertFalse((self.root/"paper_trades.jsonl").exists())

    def test_one_cent_short_then_only_one_replacement_per_stratum(self):
        result = self.call(ticket_budget=1004.99)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["proposals"], [])
        self.assertEqual(len(result["checks"]), 6)
        self.assertEqual(self.host["get_realtime_quote"].call_count, 6)

    def test_later_session_and_pending_recovery_do_not_propose(self):
        self.day += timedelta(days=1)
        self.assertEqual(self.call()["reason"], "not_first_open_session_of_week")
        self.day -= timedelta(days=1)
        (self.root / ".ledger-recovery.json").write_text("fixture")
        self.assertEqual(self.call()["reason"], "paper_recovery_pending")
        self.host["get_realtime_quote"].assert_not_called()