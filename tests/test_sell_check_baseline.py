import json
import sys
import tempfile
import unittest
from pathlib import Path

from filelock import FileLock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class SellCheckBaseline(unittest.TestCase):
    def setUp(self):
        from sell_checker import evaluate_price, read_position_snapshot

        self.evaluate_price = evaluate_price
        self.read_position_snapshot = read_position_snapshot
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.lock = FileLock(str(self.root / "fixture.lock"))
        self.position = {
            "symbol": "600000",
            "position_id": "pos.real.fixture",
            "status": "active",
            "shares": 100,
            "stop_loss": 10.0,
        }
        self.quote = {
            "price": 9.90,
            "observed_at": "2026-12-03T10:05:00+08:00",
            "kind": "intraday",
        }

    def test_pending_recovery_blocks_without_changing_ledger(self):
        from real_ledger import RealRecoveryStore

        fixtures = {
            "positions.json": json.dumps({"positions": [self.position]}).encode(),
            "trades.json": b"[]",
            "account.json": b'{"available_cash":1000}',
            RealRecoveryStore.JOURNAL: b"synthetic pending recovery marker",
        }
        for name, data in fixtures.items():
            (self.root / name).write_bytes(data)

        result = self.read_position_snapshot(
            self.root, self.lock, domain="real", symbol="600000"
        )

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "ledger_recovery_required")
        for name, data in fixtures.items():
            self.assertEqual((self.root / name).read_bytes(), data, name)

    def test_existing_stop_number_is_not_an_agreed_trigger_rule(self):
        result = self.evaluate_price(self.position, None, self.quote)
        self.assertEqual(result["status"], "plan_unconfirmed")
        self.assertEqual(result["reference_price"], 9.90)
        self.assertFalse(result["hard_trigger_confirmed"])

    def test_same_intraday_quote_respects_the_effective_confirmation_rule(self):
        plan = {
            "domain": "real",
            "position_id": self.position["position_id"],
            "version": 1,
            "effective_at": "2026-12-02T15:30:00+08:00",
            "hard_stop": 10.0,
        }
        touched = self.evaluate_price(
            self.position, dict(plan, confirmation="intraday"), self.quote
        )
        awaiting_close = self.evaluate_price(
            self.position, dict(plan, confirmation="close"), self.quote
        )
        self.assertTrue(touched["hard_trigger_confirmed"])
        self.assertEqual(awaiting_close["status"], "awaiting_close")
        self.assertFalse(awaiting_close["hard_trigger_confirmed"])

        close = dict(
            self.quote, price=10.10, kind="official_close",
            observed_at="2026-12-03T15:00:00+08:00"
        )
        closed = self.evaluate_price(
            self.position, dict(plan, confirmation="close"), close
        )
        self.assertEqual(closed["status"], "not_triggered")
        self.assertFalse(closed["hard_trigger_confirmed"])


if __name__ == "__main__":
    unittest.main()