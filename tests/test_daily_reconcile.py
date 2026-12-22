"""Reconciliation accounting identities; synthetic complete histories only."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class DailyReconcileTests(unittest.TestCase):
    def run_case(self, cash, positions, trades):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            documents = {
                "account.json": {"total_capital": 10000,
                                 "available_cash": cash,
                                 "updated": date.today().isoformat()},
                "positions.json": {"positions": positions},
                "trades.json": trades,
            }
            for name, value in documents.items():
                (root/name).write_text(json.dumps(value), encoding="utf-8")
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            ns = dict(json=json, sys=sys, date=date, datetime=datetime,
                      BASE=root, TOL=.01, STALE_DAYS=10)
            functions_from(
                BASE/"daily_reconcile.py", ["_evaluate", "reconcile", "main"], ns)
            with contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as caught:
                    ns["main"]()
            self.assertEqual(
                {name: (root/name).read_bytes() for name in documents}, before)
            return caught.exception.code, json.loads(output.getvalue())

    def assert_pass(self, cash, positions, trades):
        code, result = self.run_case(cash, positions, trades)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "PASS", result)
        self.assertTrue(result["checks"]["T1_triangle"]["pass"])
        self.assertTrue(result["checks"]["T2_replay_sync"]["pass"])

    def test_closed_position_excluded_and_realized_profit_included(self):
        self.assert_pass(10190, [{
            "symbol": "600000", "status": "closed",
            "shares": 100, "cost": 10.05}], [
            {"symbol": "600000", "action": "buy", "shares": 100},
            {"symbol": "600000", "action": "sell", "shares": 100, "pnl": 190},
        ])

    def test_partial_close_retains_only_remaining_cost(self):
        self.assert_pass(9090, [{
            "symbol": "600000", "status": "active",
            "shares": 100, "cost": 10}], [
            {"symbol": "600000", "action": "buy", "shares": 200},
            {"symbol": "600000", "action": "sell", "shares": 100, "pnl": 90},
        ])

    def test_same_symbol_active_rows_are_summed(self):
        self.assert_pass(7000, [
            {"symbol": "600000", "status": "active", "shares": 100, "cost": 10},
            {"symbol": "600000", "status": "active", "shares": 200, "cost": 10},
        ], [{"symbol": "600000", "action": "buy", "shares": 300}])

    def test_cli_discrepancy_exits_nonzero_with_report(self):
        code, report = self.run_case(9999, [], [])
        self.assertEqual((code, report["status"]), (1, "FAIL"))
        self.assertEqual(report["checks"]["T1_triangle"]["diff"], 1)

    def test_dispatch_returns_business_failure_without_altering_books(self):
        from unittest.mock import patch
        from filelock import FileLock
        import main as gl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            positions, trades, account = (
                root / name for name in ("positions.json", "trades.json", "account.json"))
            for path, value in (
                (positions, {"positions": []}), (trades, []),
                (account, {"total_capital": 10000, "available_cash": 9999}),
            ):
                path.write_text(json.dumps(value), encoding="utf-8")
            books = (positions, trades, account)
            with patch.multiple(
                gl, POSITIONS_PATH=str(positions), TRADES_PATH=str(trades),
                ACCOUNT_PATH=str(account), DATA_LOCK=FileLock(str(root / "guanlan.lock")),
            ):
                def query():
                    output = io.StringIO()
                    with patch.object(sys, "stdin", io.StringIO(
                        '{"command":"daily_reconcile"}'
                    )), contextlib.redirect_stdout(output):
                        gl.main()
                    return json.loads(output.getvalue())

                before = [path.read_bytes() for path in books]
                result = query()
                self.assertEqual((result["status"], result["result"]["status"]),
                                 ("success", "FAIL"))
                self.assertEqual([path.read_bytes() for path in books], before)

                trades.write_bytes(b"invalid ledger")
                before = [path.read_bytes() for path in books]
                result = query()
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["error_code"], "reconciliation_unavailable")
                self.assertEqual([path.read_bytes() for path in books], before)


if __name__ == "__main__":
    unittest.main()