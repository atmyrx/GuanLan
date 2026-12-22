"""Offline PR regressions. Run: python -B -m unittest discover -s tests -v."""
import ast
import importlib.util
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from filelock import FileLock

BASE = Path(__file__).resolve().parents[1]


def functions_from(path, names, namespace):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    selected = [n for n in tree.body
                if isinstance(n, ast.FunctionDef) and n.name in names]
    if {n.name for n in selected} != set(names):
        raise AssertionError("Required production functions missing")
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"),
         namespace)
    return namespace


class PaperRegression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        spec = importlib.util.spec_from_file_location(
            "paper_pr_test", BASE / "paper_trading.py")
        self.paper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.paper)
        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                from datetime import timezone
                instant = datetime(
                    2026, 10, 19, 10, 0,
                    tzinfo=timezone(timedelta(hours=8)))
                if tz is not None:
                    return instant.astimezone(tz)
                return instant.replace(tzinfo=None)
        self.paper.datetime = FixedDatetime
        for key, filename in (
            ("P_POSITIONS", "positions.json"), ("P_TRADES", "trades.jsonl"),
            ("P_ACCOUNT", "account.json"), ("P_JUDGMENTS", "judgments.jsonl"),
            ("P_SNAPDIR", "snapshots")):
            setattr(self.paper, key, str(root / filename))
        (root / "account.json").write_text(json.dumps({
            "paper_capital": 100000, "available_cash": 100000}),
            encoding="utf-8")
        ns = {"datetime": self.paper.datetime, "_LIFT_UNSET": object(),
              "_market_factor": lambda *a, **k: (None, "bear", {}),
              "_load_risk_state": lambda: {},
              "read_trades": lambda: [], "read_positions": lambda: [],
              "read_account": lambda: {"total_capital": 100000},
              "_calc_fees": lambda *a: {"total_fee": 5}}
        functions_from(BASE / "main.py", [
            "_planned_buy_costs", "_risk_gate_check", "_consecutive_loss_count",
            "_today_realized_loss", "_mk_ex_proof_override"], ns)
        cfg = {"single_trade_risk_pct": .02,
               "daily_circuit_breaker_pct": .03,
               "monthly_risk_cap_pct": .06, "consecutive_loss_halt": 3}
        self.host = {
            "DATA_LOCK": FileLock(str(root / "data.lock")),
            "_load_risk_config": lambda: dict(cfg),
            "_risk_gate_check": ns["_risk_gate_check"],
            "_calc_fees": ns["_calc_fees"],
            "_get_name": lambda s: "TEST",
            "_tushare_api": lambda *a, **k: {
                "fields": ["cal_date", "is_open"],
                "items": [["20261019", 1]]},
            "get_realtime_quote": lambda s: {
                "名称": "TEST", "最新价": 10, "今开": 10,
                "最高": 10.2, "最低": 9.8, "昨收": 10,
                "成交量": 100000, "时间戳": "2026-10-19 10:00:00"},
        }
        self.params = {"group": "exp", "intent": "intuition_test",
                       "expectation": "offline fixture", "shares": 100,
                       "stop_loss": 9, "target": 12}

    def test_market_opinion_must_not_hide_loss_halt(self):
        rows = [{"symbol": "600000", "action": "sell",
                 "price": 10, "shares": 100,
                 "date": "2020-01-01", "pnl": -1}
                for _ in range(3)]
        Path(self.paper.P_TRADES).write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        before = Path(self.paper.P_ACCOUNT).read_bytes()
        result = self.paper.handle("paper_buy", self.params, "600000", {},
                                   host=self.host)
        self.assertEqual(result.get("status"), "rejected", result)
        self.assertIn("consecutive_losses", result.get("calc", {}))
        self.assertEqual(before, Path(self.paper.P_ACCOUNT).read_bytes())
        self.assertFalse(Path(self.paper.P_POSITIONS).exists())

    def test_market_opinion_must_not_hide_daily_breaker(self):
        row = {"symbol": "600000", "action": "sell",
               "price": 10, "shares": 100,
               "date": "2026-10-19", "pnl": -4000}
        Path(self.paper.P_TRADES).write_text(
            json.dumps(row) + "\n", encoding="utf-8")
        result = self.paper.handle("paper_buy", self.params, "600000", {},
                                   host=self.host)
        self.assertEqual(result.get("status"), "rejected", result)
        self.assertIn("daily_limit", result.get("calc", {}))
        self.assertFalse(Path(self.paper.P_POSITIONS).exists())

    def test_budget_opinion_must_not_hide_monthly_cap(self):
        params = dict(self.params, shares=7000)
        result = self.paper.handle("paper_buy", params, "600000", {},
                                   host=self.host)
        self.assertEqual(result.get("status"), "rejected", result)
        self.assertIn("monthly_cap", result.get("calc", {}))
        self.assertFalse(Path(self.paper.P_POSITIONS).exists())

    def test_two_advisories_allow_trade_when_mandatory_rules_pass(self):
        params = dict(self.params, shares=2000)
        result = self.paper.handle("paper_buy", params, "600000", {},
                                   host=self.host)
        self.assertEqual(result.get("status"), "added", result)
        self.assertEqual(len(result.get("gate_opinions", [])), 2)
        account = json.loads(Path(self.paper.P_ACCOUNT).read_text(
            encoding="utf-8"))
        self.assertEqual(account["available_cash"], 79995)

    def test_corrupt_ledgers_fail_without_writing(self):
        files = [Path(self.paper.P_POSITIONS), Path(self.paper.P_TRADES),
                 Path(self.paper.P_ACCOUNT), Path(self.paper.P_JUDGMENTS)]
        original = {p: p.read_bytes() if p.exists() else None for p in files}
        for broken in files[:3]:
            with self.subTest(file=broken.name):
                for p, data in original.items():
                    if data is None:
                        if p.exists():
                            p.unlink()
                    else:
                        p.write_bytes(data)
                broken.write_text("{INVALID", encoding="utf-8")
                before = {p: p.read_bytes() if p.exists() else None
                          for p in files}
                result = self.paper.handle(
                    "paper_buy", self.params, "600000", {}, host=self.host)
                self.assertEqual(result.get("status"), "error", result)
                after = {p: p.read_bytes() if p.exists() else None
                         for p in files}
                self.assertEqual(before, after)
                self.assertFalse(Path(self.paper.P_SNAPDIR).exists())

    def test_operation_lock_held_before_quote(self):
        quote = self.host["get_realtime_quote"]
        observed = []

        def checked_quote(symbol):
            observed.append(self.host["DATA_LOCK"].is_locked)
            return quote(symbol)

        self.host["get_realtime_quote"] = checked_quote
        result = self.paper.handle(
            "paper_buy", self.params, "600000", {}, host=self.host)
        self.assertEqual(result.get("status"), "added", result)
        self.assertEqual(observed, [True])
        self.assertFalse(self.host["DATA_LOCK"].is_locked)

    def seed_position(self):
        Path(self.paper.P_POSITIONS).write_text(json.dumps({
            "positions": [{"symbol": "600000", "name": "TEST",
                           "group": "exp", "status": "active",
                           "shares": 100, "cost": 10,
                           "stop_loss": 9, "target": 12,
                           "entry_date": "2020-01-01"}]}),
            encoding="utf-8")
        self.host["read_positions"] = lambda: []

    def test_portfolio_explicit_triggers_preserve_legacy_distance(self):
        self.seed_position()
        result = self.paper.handle(
            "paper_portfolio", {}, "", {}, host=self.host)
        row = result["positions"][0]
        self.assertEqual(row["to_stop_pct"], -10)
        self.assertIs(row.get("stop_hit"), False)
        self.assertIs(row.get("target_hit"), False)
        self.assertEqual(row.get("stop_loss"), 9)
        self.assertEqual(row.get("target"), 12)
        self.assertIs(result.get("valuation_complete"), True)

    def test_portfolio_stop_hit_at_boundary(self):
        self.seed_position()
        original = self.host["get_realtime_quote"]
        self.host["get_realtime_quote"] = lambda s: dict(
            original(s), **{"最新价": 9})
        result = self.paper.handle(
            "paper_portfolio", {}, "", {}, host=self.host)
        self.assertIs(result["positions"][0].get("stop_hit"), True)
        self.assertIs(result["positions"][0].get("target_hit"), False)

    def test_portfolio_missing_quote_is_not_zero_pnl(self):
        self.seed_position()
        self.host["get_realtime_quote"] = lambda s: {"error": "offline"}
        result = self.paper.handle(
            "paper_portfolio", {}, "", {}, host=self.host)
        self.assertIsNone(result.get("unrealized_total"))
        self.assertIs(result.get("valuation_complete"), False)
        self.assertEqual(result.get("missing_quotes"), ["600000"])
        row = result["positions"][0]
        self.assertIsNone(row.get("stop_hit"))
        self.assertIsNone(row.get("target_hit"))

    def test_invalid_buy_values_fail_before_writing(self):
        cases = [
            {"shares": 100.5}, {"shares": True},
            {"stop_loss": float("nan")},
            {"target": float("nan")}, {"target": float("inf")},
            {"target": -1}, {"conviction": float("nan")},
            {"conviction": float("inf")}, {"conviction": 1.1},
            {"conviction": -0.1},
        ]
        for values in cases:
            with self.subTest(values=values):
                self.setUp()
                account = Path(self.paper.P_ACCOUNT)
                before = account.read_bytes()
                result = self.paper.handle(
                    "paper_buy", dict(self.params, **values),
                    "600000", {}, host=self.host)
                self.assertIn(result.get("status"), ("error", "rejected"),
                              result)
                self.assertEqual(account.read_bytes(), before)
                self.assertFalse(Path(self.paper.P_POSITIONS).exists())
                # Validation errors must not reach snapshot/transaction writes.
                self.assertFalse(Path(self.paper.P_SNAPDIR).exists())

    def test_valid_json_with_invalid_position_schema_fails_closed(self):
        for value in ({}, {"positions": None}, {"positions": {}}):
            with self.subTest(value=value):
                self.setUp()
                path = Path(self.paper.P_POSITIONS)
                path.write_text(json.dumps(value), encoding="utf-8")
                before = path.read_bytes()
                result = self.paper.handle(
                    "paper_buy", self.params, "600000", {}, host=self.host)
                self.assertEqual(result.get("status"), "error", result)
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(Path(self.paper.P_SNAPDIR).exists())

    def test_zero_conviction_is_recorded(self):
        result = self.paper.handle(
            "paper_buy", dict(self.params, conviction=0),
            "600000", {}, host=self.host)
        self.assertEqual(result.get("status"), "added", result)
        self.assertEqual(result["judgment"]["probability"], 0)
        rows = [json.loads(line) for line in
                Path(self.paper.P_JUDGMENTS).read_text(
                    encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["probability"], 0)

    def test_negative_buy_quantity_cannot_create_money(self):
        params = dict(self.params, shares=-100)
        before = Path(self.paper.P_ACCOUNT).read_bytes()
        result = self.paper.handle("paper_buy", params, "600000", {},
                                   host=self.host)
        self.assertIn(result.get("status"), ("error", "rejected"), result)
        self.assertEqual(before, Path(self.paper.P_ACCOUNT).read_bytes())
        self.assertFalse(Path(self.paper.P_POSITIONS).exists())


class PaperBoundaryRegression(unittest.TestCase):
    setUp = PaperRegression.setUp
    seed_position = PaperRegression.seed_position

    def test_stale_quote_cannot_book(self):
        original = self.host["get_realtime_quote"]
        self.host["get_realtime_quote"] = lambda s: dict(
            original(s), **{"时间戳": "2026-10-19 09:50:00"})
        before = Path(self.paper.P_ACCOUNT).read_bytes()
        result = self.paper.handle(
            "paper_buy", self.params, "600000", {}, host=self.host)
        self.assertEqual(result.get("status"), "rejected", result)
        self.assertEqual(result.get("reason"), "quote_timestamp_invalid_or_stale")
        self.assertEqual(Path(self.paper.P_ACCOUNT).read_bytes(), before)
        self.assertFalse(Path(self.paper.P_POSITIONS).exists())

    def test_calendar_closed_cannot_book(self):
        self.host["_tushare_api"] = lambda *a, **k: {
            "fields": ["cal_date", "is_open"],
            "items": [["20261019", 0]]}
        result = self.paper.handle(
            "paper_buy", self.params, "600000", {}, host=self.host)
        self.assertEqual(result.get("status"), "rejected", result)
        self.assertEqual(result.get("reason"), "trading_day_unconfirmed")
        self.assertFalse(Path(self.paper.P_POSITIONS).exists())

    def test_missing_account_with_position_cannot_reinitialize(self):
        self.seed_position()
        Path(self.paper.P_ACCOUNT).unlink()
        before = Path(self.paper.P_POSITIONS).read_bytes()
        result = self.paper.handle(
            "paper_portfolio", {}, "", {}, host=self.host)
        self.assertEqual(result.get("status"), "error", result)
        self.assertFalse(Path(self.paper.P_ACCOUNT).exists())
        self.assertEqual(Path(self.paper.P_POSITIONS).read_bytes(), before)

    def test_empty_portfolio_does_not_persist_initial_capital(self):
        Path(self.paper.P_ACCOUNT).unlink()
        self.host["read_positions"] = lambda: []
        result = self.paper.handle(
            "paper_portfolio", {}, "", {}, host=self.host)
        self.assertNotEqual(result.get("status"), "error", result)
        self.assertFalse(Path(self.paper.P_ACCOUNT).exists())


class StopRegression(unittest.TestCase):
    def test_suffixed_daily_code_matches_six_digit_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {"fields": ["ts_code", "close", "low", "high"],
                       "items": [["600000.SH", 10, 8, 11]]}
            (root / "kline_daily_20261013.json").write_text(
                json.dumps(payload), encoding="utf-8")
            ns = {"DATA_DIR": root, "json": json, "date": date}
            functions_from(BASE / "settle_results.py",
                           ["local_close", "scan_stop_hit"], ns)
            hit, price, scanned = ns["scan_stop_hit"](
                "600000", "2026-10-12", "2026-10-13", 9, "up")
            self.assertEqual(hit, "2026-10-13")
            self.assertEqual(price, 9)
            self.assertEqual(scanned, 1)


if __name__ == "__main__":
    unittest.main()