"""Direct real IO must not bypass pending recovery; synthetic paths only."""
import json
import unittest
import test_real_transaction_failures as fixtures
from real_ledger import RealRecoveryStore

class RealDirectRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RealTransactionFailures(
            methodName="test_buy_cash_failure_preserves_all_ledgers")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.ns = self.fixture.ns
        self.root = self.fixture.root
        self.store = RealRecoveryStore(
            self.root, {p.name for p in self.fixture.paths.values()})

    def leave_uncommitted_cash(self):
        with self.ns["DATA_LOCK"]:
            self.store.prepare({
                "account.json": json.dumps({
                    "total_capital": 10000,
                    "available_cash": 9000}).encode("utf-8")})
            self.store.apply_one("account.json")
        self.assertTrue((self.root / self.store.JOURNAL).exists())

    def test_direct_account_read_recovers_before_returning(self):
        self.leave_uncommitted_cash()
        account = self.ns["read_account"]()
        self.assertEqual(account["available_cash"], 10000)
        self.assertFalse((self.root / self.store.JOURNAL).exists())

    def test_direct_save_recovers_before_writing(self):
        self.leave_uncommitted_cash()
        self.ns["save_positions"]([])
        account = json.loads(
            self.fixture.paths["ACCOUNT_PATH"].read_bytes())
        self.assertEqual(account["available_cash"], 10000)
        self.assertFalse((self.root / self.store.JOURNAL).exists())
        self.assertEqual(json.loads(
            self.fixture.paths["POSITIONS_PATH"].read_bytes())["positions"], [])

if __name__ == "__main__":
    unittest.main()