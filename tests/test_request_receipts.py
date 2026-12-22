"""Pure receipt contracts; synthetic arguments, no credentials or IO."""
import unittest
import request_receipts as receipts

class RequestReceiptTests(unittest.TestCase):
    def setUp(self):
        self.account = {"available_cash": 10000}
        self.digest = receipts.fingerprint(
            "buy", {"symbol": "600000", "shares": 100})
        self.result = {"status": "added", "fees": {"total": 5}}

    def test_replay_returns_original_receipt_without_mutating_account(self):
        updated = receipts.record(
            self.account, "fixture:1", self.digest, self.result)
        self.assertNotIn(receipts.FIELD, self.account)
        self.assertEqual(
            receipts.lookup(updated, "fixture:1", self.digest), self.result)
        self.assertEqual(
            receipts.record(updated, "fixture:1", self.digest, self.result),
            updated)

    def test_same_id_different_arguments_rejected(self):
        updated = receipts.record(
            self.account, "fixture:1", self.digest, self.result)
        other = receipts.fingerprint("buy", {"shares": 200})
        with self.assertRaises(receipts.ReceiptError):
            receipts.lookup(updated, "fixture:1", other)

    def test_existing_receipt_cannot_be_replaced(self):
        updated = receipts.record(
            self.account, "fixture:1", self.digest, self.result)
        with self.assertRaises(receipts.ReceiptError):
            receipts.record(
                updated, "fixture:1", self.digest, {"status": "closed"})

    def test_receipt_copies_isolate_mutations(self):
        updated = receipts.record(
            self.account, "fixture:1", self.digest, self.result)
        self.result["fees"]["total"] = 999
        replay = receipts.lookup(updated, "fixture:1", self.digest)
        self.assertEqual(replay["fees"]["total"], 5)
        replay["fees"]["total"] = 888
        self.assertEqual(
            receipts.lookup(updated, "fixture:1", self.digest)["fees"]["total"], 5)

    def test_invalid_ids_rejected_and_missing_id_is_compatible(self):
        for value in ("", "../x", " x", True, 123, "x" * 129):
            with self.subTest(value=value):
                with self.assertRaises(receipts.ReceiptError):
                    receipts.request_key(value)
        self.assertIsNone(receipts.request_key(None))
        self.assertIsNone(receipts.lookup(self.account, None, self.digest))

    def test_fingerprint_stable_for_object_key_order(self):
        self.assertEqual(
            receipts.fingerprint("buy", {"a": 1, "b": 2}),
            receipts.fingerprint("buy", {"b": 2, "a": 1}))
        self.assertNotEqual(
            receipts.fingerprint("buy", {"a": 1}),
            receipts.fingerprint("sell", {"a": 1}))

    def test_nonfinite_arguments_and_results_rejected(self):
        for value in (float("nan"), float("inf")):
            with self.subTest(value=str(value)):
                with self.assertRaises(receipts.ReceiptError):
                    receipts.fingerprint("buy", {"price": value})
                with self.assertRaises(receipts.ReceiptError):
                    receipts.record(
                        self.account, "fixture:1", self.digest,
                        {"price": value})

    def test_damaged_receipt_records_fail_closed(self):
        for ledger in ([], {"fixture:1": {}},
                       {"fixture:1": {"digest": self.digest, "result": []}}):
            with self.subTest(ledger=ledger):
                with self.assertRaises(receipts.ReceiptError):
                    receipts.lookup(
                        {receipts.FIELD: ledger}, "fixture:1", self.digest)

if __name__ == "__main__":
    unittest.main()