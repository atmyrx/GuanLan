"""Real-ledger read contracts; AST extraction, no production imports."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
import real_ledger as _real_ledger
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class RealLedgerReads(unittest.TestCase):
    def test_corrupt_ledgers_raise_instead_of_returning_empty(self):
        cases = [
            ("read_positions", "POSITIONS_PATH"),
            ("read_trades", "TRADES_PATH"),
            ("read_account", "ACCOUNT_PATH"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for function, variable in cases:
                with self.subTest(function=function):
                    path = Path(tmp) / (function + ".json")
                    path.write_text("{INVALID", encoding="utf-8")
                    before = path.read_bytes()
                    # Core parsing contract only. Actual decorated access is
                    # covered by test_real_direct_recovery.
                    ns = {"os": os, "json": json, variable: str(path),
                          "_real_ledger": _real_ledger,
                          "real_ledger_transaction": lambda f: f}
                    functions_from(BASE / "main.py", [function], ns)
                    try:
                        with self.assertRaises(
                                (ValueError, OSError),
                                msg="corrupt ledger must not become empty state"):
                            ns[function]()
                    finally:
                        self.assertEqual(path.read_bytes(), before)

    def test_missing_account_never_probes_another_path(self):
        configured = "synthetic-missing-account.json"
        probed = []

        def missing(path):
            probed.append(path)
            return False

        ns = {
            "os": SimpleNamespace(path=SimpleNamespace(exists=missing)),
            "json": json,
            "ACCOUNT_PATH": configured,
            "_real_ledger": _real_ledger,
            "real_ledger_transaction": lambda f: f,
        }
        functions_from(BASE / "main.py", ["read_account"], ns)
        # Missing-account initialization policy is separate; any returned
        # default must never originate from a different account path.
        ns["read_account"]()
        self.assertEqual(
            probed, [configured],
            "missing configured account must not fall back to production")


if __name__ == "__main__":
    unittest.main()