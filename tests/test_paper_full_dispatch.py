"""Full main-to-paper dispatch acceptance, synthetic environment only."""
import importlib.util
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
import main as gl
import test_real_full_dispatch as fixture

class PaperFullDispatchTests(unittest.TestCase):
    setUp = fixture.RealFullDispatchTests.setUp
    write = fixture.RealFullDispatchTests.write
    read = fixture.RealFullDispatchTests.read
    dispatch = fixture.RealFullDispatchTests.dispatch

    def setup_paper(self):
        spec = importlib.util.spec_from_file_location(
            "paper_acceptance_fixture", Path(gl.__file__).with_name("paper_trading.py"))
        paper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(paper)
        self.instant = datetime(2026, 10, 19, 10,
                                tzinfo=timezone(timedelta(hours=8)))
        case = self
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = case.instant
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
        paper.datetime = Clock
        for key, name in (
            ("P_POSITIONS", "paper_positions.json"),
            ("P_TRADES", "paper_trades.jsonl"),
            ("P_ACCOUNT", "paper_account.json"),
            ("P_JUDGMENTS", "judgments.jsonl"),
            ("P_SNAPDIR", "snapshots")):
            setattr(paper, key, str(self.root / name))
        self.write("paper_account.json",
                   {"paper_capital": 100000, "available_cash": 100000})
        for name, value in (
            ("_PAPER", paper),
            ("get_realtime_quote", lambda symbol: {
                "名称": "SYNTHETIC", "最新价": 10, "今开": 10,
                "最高": 10.2, "最低": 9.8, "昨收": 10,
                "成交量": 100000,
                "时间戳": self.instant.strftime("%Y-%m-%d %H:%M:%S"),
                "source": "synthetic"}),
            ("_tushare_api", lambda *a, **k: {
                "fields": ["cal_date", "is_open"],
                "items": [[self.instant.strftime("%Y%m%d"), 1]]})):
            p = patch.object(gl, name, value)
            p.start()
            self.addCleanup(p.stop)
        return paper

    def paper_snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes()
                for p in self.root.rglob("*") if p.is_file()
                and p.suffix in (".json", ".jsonl")}

    def buy_params(self):
        return {"group": "exp", "intent": "intuition_test",
                "expectation": "synthetic acceptance", "shares": 200,
                "stop_loss": 9, "target": 12,
                "request_id": "fixture:paper:buy"}

    def test_buy_t1_partial_full_and_replays(self):
        self.setup_paper()
        params = self.buy_params()
        first = self.dispatch("paper_buy", params)
        self.assertEqual(first["status"], "added", first)
        before = self.paper_snapshot()
        self.assertEqual(self.dispatch("paper_buy", params), first)
        self.assertEqual(self.paper_snapshot(), before)
        same_day = self.dispatch("paper_sell", {"intent": "discipline"})
        self.assertEqual(same_day["status"], "rejected", same_day)
        self.assertEqual(same_day["reason"], "t1_locked")
        self.instant += timedelta(days=1)
        for request_id, quantity in (("fixture:paper:partial", 100),
                                     ("fixture:paper:close", None)):
            params = {"intent": "discipline", "request_id": request_id}
            if quantity is not None:
                params["shares"] = quantity
            first = self.dispatch("paper_sell", params)
            self.assertEqual(first["status"], "closed", first)
            before = self.paper_snapshot()
            self.assertEqual(self.dispatch("paper_sell", params), first)
            self.assertEqual(self.paper_snapshot(), before)
        trades = [json.loads(line) for line in
                  (self.root / "paper_trades.jsonl").read_text(
                      encoding="utf-8").splitlines()]
        self.assertEqual(len(trades), 3)
        fees = sum(t["fees"]["total_fee"] for t in trades)
        self.assertEqual(self.read("paper_account.json")["available_cash"],
                         round(100000 - fees, 2))
        self.assertEqual(self.read("paper_positions.json")["positions"][0]["status"],
                         "closed")
        self.assertEqual(self.read("positions.json"), {"positions": []})
        portfolio = self.dispatch("paper_portfolio", {})
        self.assertEqual(portfolio["positions"], [])
        self.assertTrue(portfolio["valuation_complete"])

    def test_conflicting_id_does_not_change_paper_or_real(self):
        self.setup_paper()
        params = self.buy_params()
        self.assertEqual(self.dispatch("paper_buy", params)["status"], "added")
        before = self.paper_snapshot()
        params["shares"] = 300
        result = self.dispatch("paper_buy", params)
        self.assertEqual(result["error_code"], "request_id_conflict", result)
        self.assertEqual(self.paper_snapshot(), before)

if __name__ == "__main__":
    unittest.main()