"""Pure confirmed-fill input contracts; no main import, network or ledger."""
import copy
import unittest
from datetime import datetime, timezone, timedelta
from confirmed_fill import FillValidationError, normalize_fill, fill_identity, economic_digest

NOW = datetime(2026, 11, 2, 10, tzinfo=timezone(timedelta(hours=8)))

class ConfirmedFillValidation(unittest.TestCase):
    def fixture(self):
        return {
            "request_id": "fixture.request.1", "account_alias": "test-account",
            "execution_id": "fill-001", "symbol": "600000", "side": "buy",
            "executed_at": "2026-11-02T09:35:00+08:00",
            "price": "10.05", "shares": 100,
            "fee_mode": "actual", "total_fee": "5.04",
            "evidence_type": "manual_confirmation",
            "evidence_ref": "synthetic-reference"}

    def normalize(self, **changes):
        raw = self.fixture()
        raw.update(changes)
        return normalize_fill(raw, now=NOW)

    def test_normalization_preserves_input_and_explicit_zero_fee(self):
        raw = self.fixture()
        raw["total_fee"] = 0
        before = copy.deepcopy(raw)
        normalized = normalize_fill(raw, now=NOW)
        self.assertEqual(raw, before)
        self.assertEqual(normalized["total_fee"], "0.00")
        self.assertEqual(normalized["price"], "10.05")
        self.assertEqual(normalized["shares"], 100)

    def test_invalid_numbers_and_quantities_rejected(self):
        for key, values in {
            "price": [None, True, 0, -1, "nan", "inf"],
            "shares": [None, True, 0, -1, 1.5],
            "total_fee": [None, True, -1, "nan", "inf", "0.001"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(FillValidationError):
                        self.normalize(**{key: value})

    def test_required_identity_and_evidence_are_not_invented(self):
        for key in ("request_id", "account_alias", "execution_id",
                    "evidence_type", "evidence_ref"):
            with self.subTest(key=key):
                with self.assertRaises(FillValidationError):
                    self.normalize(**{key: ""})
        for changes in ({"symbol": "600000.SH"}, {"side": "hold"},
                        {"evidence_type": "broker_auto_verified"},
                        {"fee_mode": "estimated"}):
            with self.subTest(changes=changes):
                with self.assertRaises(FillValidationError):
                    self.normalize(**changes)

    def test_timestamp_requires_china_offset_and_not_future(self):
        for value in ("2026-11-02", "2026-11-02T09:35:00",
                      "2026-11-02T09:35:00+00:00",
                      "2026-11-02T10:00:01+08:00", "invalid"):
            with self.subTest(value=value):
                with self.assertRaises(FillValidationError):
                    self.normalize(executed_at=value)

    def test_request_change_does_not_change_fill_identity_or_economics(self):
        a = self.normalize()
        b = self.normalize(request_id="fixture.request.2")
        self.assertEqual(fill_identity(a), fill_identity(b))
        self.assertEqual(economic_digest(a), economic_digest(b))

    def test_same_fill_changed_economics_is_detectable(self):
        a = self.normalize()
        for changes in ({"price": 11}, {"shares": 200},
                        {"total_fee": 6}, {"side": "sell"}):
            b = self.normalize(**changes)
            self.assertEqual(fill_identity(a), fill_identity(b))
            self.assertNotEqual(economic_digest(a), economic_digest(b))

    def test_distinct_fill_and_account_are_not_deduplicated_by_price_quantity(self):
        a = self.normalize()
        for changes in ({"execution_id": "fill-002"},
                        {"account_alias": "another-account"},
                        {"executed_at": "2026-10-30T09:35:00+08:00"}):
            b = self.normalize(**changes)
            self.assertNotEqual(fill_identity(a), fill_identity(b))

if __name__ == "__main__":
    unittest.main()