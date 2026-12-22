"""Block-trade contracts; synthetic data only."""
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pandas as pd
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class BlockTradeContractTests(unittest.TestCase):
    def fixture(self, frame=None, error=None):
        fetch = Mock(return_value=frame, side_effect=error)
        ns = {
            "datetime": datetime, "timedelta": timedelta, "pd": pd,
            "ak": SimpleNamespace(stock_dzjy_mrmx=fetch),
            "safe_request": lambda fn, **kwargs: fn(**kwargs)}
        functions_from(BASE / "gl_datahub.py", ["_ak_block_trade"], ns)
        return ns, fetch

    def test_legal_enum_and_security_code_column(self):
        ns, fetch = self.fixture(pd.DataFrame([
            {"证券代码": "601899", "成交价": 29.0},
            {"证券代码": "000001", "成交价": 10.0}]))
        result = ns["_ak_block_trade"]("601899", 30)
        self.assertEqual(fetch.call_args.kwargs["symbol"], "A股")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["records"][0]["证券代码"], "601899")

    def test_empty_table_is_not_source_failure(self):
        ns, _ = self.fixture(pd.DataFrame())
        result = ns["_ak_block_trade"]("601899")
        self.assertNotIn("error", result)
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["records"], [])

    def test_exception_and_none_are_unavailable(self):
        for frame, error in ((None, None), (None, KeyError("PRIVATE_MARKER"))):
            ns, _ = self.fixture(frame, error)
            result = ns["_ak_block_trade"]("601899")
            self.assertEqual(result["error_code"], "block_trade_source_unavailable")
            self.assertNotIn("PRIVATE_MARKER", str(result))
            self.assertNotIn("records", result)

    def test_unrecognized_code_column_is_error(self):
        ns, _ = self.fixture(pd.DataFrame([{"unknown": "601899"}]))
        result = ns["_ak_block_trade"]("601899")
        self.assertEqual(result["error_code"], "block_trade_schema_invalid")

    def test_scan_preserves_failure_and_filters_security_code(self):
        for response in (
            {"error": "unavailable", "error_code": "block_trade_source_unavailable"},
            {"records": [{"证券代码": "601899"}, {"证券代码": "000001"}]}
        ):
            ns = {
                "datetime": datetime,
                "_ak_lhb_detail": lambda *a: {"records": []},
                "_ak_block_trade": lambda *a: response,
                "_ak_share_unlock": lambda: [],
                "_ak_earnings_forecast": lambda: ([], "20260930")}
            functions_from(BASE / "gl_datahub.py", ["scan_events"], ns)
            result = ns["scan_events"](["601899"], 30)["results"]["大宗交易"]
            if "error" in response:
                self.assertEqual(result["error_code"], response["error_code"])
                self.assertNotIn("count", result)
            else:
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["records"], [{"证券代码": "601899"}])


class EventSymbolsTests(unittest.TestCase):
    def fixture(self):
        import json
        block = Mock(return_value={"records": [{"证券代码": "601899"}]})
        ns = {
            "json": json, "datetime": datetime,
            "read_watchlist": Mock(side_effect=AssertionError("unexpected fallback")),
            "_ak_lhb_detail": lambda *a: {"records": []},
            "_ak_block_trade": block,
            "_ak_share_unlock": lambda: [],
            "_ak_earnings_forecast": lambda: ([], "20260930")}
        functions_from(BASE / "gl_datahub.py", ["scan_events"], ns)
        return ns, block

    def test_supported_shapes_preserve_events(self):
        for symbols in (["601899"], '["601899"]', "601899",
                        "601899,000001", ["601899", "601899"]):
            with self.subTest(symbols=symbols):
                ns, block = self.fixture()
                result = ns["scan_events"](symbols, 30)
                self.assertIsInstance(result["symbols"], list)
                self.assertEqual(result["results"]["大宗交易"]["count"], 1)
                block.assert_called_once()

    def test_invalid_input_stops_before_fetch_or_watchlist(self):
        for symbols in ('["601899"', '{"code":"601899"}', "601899,",
                        [601899], ["invalid"], 601899):
            with self.subTest(symbols=symbols):
                ns, block = self.fixture()
                result = ns["scan_events"](symbols, 30)
                self.assertEqual(result["error_code"], "invalid_event_symbols")
                block.assert_not_called()
                ns["read_watchlist"].assert_not_called()


if __name__ == "__main__":
    unittest.main()