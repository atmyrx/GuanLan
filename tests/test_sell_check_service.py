import json
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from filelock import FileLock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sell_check_service import check_sell


class SellCheckService(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.lock = FileLock(str(self.root / "fixture.lock"))
        self.as_of = datetime.fromisoformat("2026-12-03T10:05:05+08:00")
        self.symbol = "600000"
        self.position_id = "pos.real.fixture"
        self.position = {
            "symbol": self.symbol,
            "name": "公开样本公司",
            "position_id": self.position_id,
            "status": "active",
            "shares": 100,
            "cost": 10.50,
        }
        self._write_positions(self.position)
        (self.root / "trades.json").write_text("[]", encoding="utf-8")
        (self.root / "real_exit_plans.jsonl").write_text(json.dumps({
            "domain": "real",
            "position_id": self.position_id,
            "version": 1,
            "state": "confirmed",
            "confirmed_at": "2026-12-02T16:00:00+08:00",
            "effective_at": "2026-12-02T16:00:00+08:00",
            "hard_stop": 10.0,
            "confirmation": "intraday",
        }) + "\n", encoding="utf-8")
        (self.root / "real_exit_triggers.jsonl").write_text(json.dumps({
            "domain": "real",
            "position_id": self.position_id,
            "plan_version": 1,
            "observed_at": "2026-12-03T10:00:00+08:00",
            "kind": "intraday",
            "price": 9.95,
        }) + "\n", encoding="utf-8")

    def _write_positions(self, position):
        with self.lock:
            (self.root / "positions.json").write_text(
                json.dumps({"positions": [position]}), encoding="utf-8"
            )

    def _ledger_bytes(self):
        return {path.name: path.read_bytes() for path in self.root.iterdir()
                if path.suffix in (".json", ".jsonl")}

    def _market(self, symbol, snapshot, *, deadline):
        return {
            "status": "ok",
            "quote": {
                "代码": symbol, "最新价": 10.20, "source": "sina",
                "时间戳": "2026-12-03 10:05:00",
            },
            "calendar": {
                "status": "ok", "exchange": "SSE",
                "flags": {date(2026, 12, 3): True},
                "source": "fixture",
            },
        }

    def _check(self, **options):
        kwargs = {"market": self._market, "now": lambda: self.as_of}
        kwargs.update(options)
        return check_sell(self.root, self.lock, domain="real",
                          symbol=self.symbol, **kwargs)

    def test_one_full_call_attempts_primary_and_one_backup_without_erasing_trigger(self):
        calls = []

        def runner(provider, payload, *, deadline):
            calls.append((provider, payload))
            return {"status": "timeout" if provider == "YouSearch" else "error"}

        before = self._ledger_bytes()
        result = self._check(runner=runner)
        self.assertEqual([name for name, _ in calls], ["YouSearch", "TavilySearch"])
        for _, payload in calls:
            text = json.dumps(payload)
            self.assertNotIn(self.position_id, text)
            self.assertNotIn("10.50", text)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["events"]["status"], "unverified")
        self.assertTrue(result["strategy_signal"]["hard_trigger_confirmed"])
        self.assertEqual(result["strategy_signal"]["trigger_source"], "confirmed_record")
        self.assertEqual(result["execution"]["reference_price"], 10.20)
        self.assertIsNone(result["execution"]["broker_sellable_shares"])
        self.assertEqual(self._ledger_bytes(), before)

    def test_fast_mode_never_calls_search(self):
        calls = []

        def runner(*args, **kwargs):
            calls.append(args)
            return {"status": "error"}

        result = self._check(fast=True, runner=runner)
        self.assertEqual(calls, [])
        self.assertEqual(result["events"]["reason"], "fast_no_event_search")
        self.assertTrue(result["strategy_signal"]["hard_trigger_confirmed"])

    def test_same_ticker_reopened_during_check_rejects_old_result(self):
        def market(symbol, snapshot, *, deadline):
            self._write_positions(dict(self.position, position_id="pos.real.reopened"))
            return self._market(symbol, snapshot, deadline=deadline)

        result = self._check(fast=True, market=market)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "position_or_plan_changed")
        self.assertNotIn("strategy_signal", result)
        self.assertNotIn("execution", result)


if __name__ == "__main__":
    unittest.main()