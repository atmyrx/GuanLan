"""Sentiment rank contracts with synthetic upstream data."""
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pandas as pd
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class SentimentRankContractTests(unittest.TestCase):
    def fixture(self, rows=None, error=None, quotes=None, quote_error=None):
        import numpy as np
        response = Mock()
        response.json.return_value = {"data": rows}
        post = Mock(return_value=response, side_effect=error)
        enrich = Mock(return_value=quotes or [], side_effect=quote_error)
        ns = {"np": np, "_req": SimpleNamespace(post=post),
              "_sina_batch_quotes": enrich}
        functions_from(BASE / "gl_analytics.py", ["_ak_sentiment_market_rank"], ns)
        return ns["_ak_sentiment_market_rank"], post, enrich

    def test_failure_is_not_an_empty_success(self):
        for rows, error in ((None, None), (None, RuntimeError("PRIVATE_MARKER"))):
            query, _, enrich = self.fixture(rows, error)
            with self.assertRaises(ValueError) as caught:
                query()
            self.assertNotIn("PRIVATE_MARKER", str(caught.exception))
            enrich.assert_not_called()

    def test_empty_ranking_remains_empty(self):
        query, post, enrich = self.fixture([])
        self.assertEqual(query(), [])
        self.assertEqual(post.call_args.kwargs["timeout"], (5, 10))
        enrich.assert_not_called()

    def test_quotes_join_by_code_not_position(self):
        rows = [{"sc": "SH600000", "rk": 1}, {"sc": "SZ000001", "rk": 2}]
        quotes = [
            {"代码": "000001", "名称": "SECOND", "最新价": 20,
             "涨跌幅": 2, "source": "sina", "时间戳": "2026-10-19 15:00:00"},
            {"代码": "600000", "名称": "FIRST", "最新价": 10,
             "涨跌幅": 1, "source": "sina", "时间戳": "2026-10-19 15:00:00"}]
        query, _, _ = self.fixture(rows, quotes=quotes)
        result = query()
        self.assertEqual([r["股票名称"] for r in result], ["FIRST", "SECOND"])
        self.assertEqual([r["最新价"] for r in result], [10, 20])
        self.assertTrue(all(r["涨跌额"] is None for r in result))

    def test_missing_or_failed_quotes_preserve_ranking(self):
        for error in (None, RuntimeError("PRIVATE_MARKER")):
            query, _, _ = self.fixture(
                [{"sc": "SH600000", "rk": 1}], quote_error=error)
            rows = query()
            self.assertEqual(rows[0]["当前排名"], 1)
            self.assertIsNone(rows[0]["最新价"])
            self.assertEqual(rows[0]["报价状态"], "缺失；停牌状态未知")
            self.assertNotIn("停牌标记", rows[0])
            self.assertNotIn("PRIVATE_MARKER", str(rows))

    def test_invalid_or_duplicate_ranks_rejected(self):
        for rows in (
            [{"sc": "SH600000", "rk": True}],
            [{"sc": "INVALID", "rk": 1}],
            [{"sc": "SH600000", "rk": 2}],
            [{"sc": "SH600000", "rk": 1}, {"sc": "SH600000", "rk": 2}],
            [{"sc": "SH600000", "rk": 1}, {"sc": "SZ000001", "rk": 1}]):
            query, _, enrich = self.fixture(rows)
            with self.assertRaises(ValueError):
                query()
            enrich.assert_not_called()

    def test_batch_preserves_details_and_discloses_rank_failure(self):
        ns = {
            "datetime": datetime,
            "_ak_sentiment_detail": lambda code: {"symbol": code},
            "_ak_sentiment_market_rank": Mock(
                side_effect=ValueError("PRIVATE_MARKER"))}
        functions_from(BASE / "gl_analytics.py", ["sentiment_scan"], ns)
        result = ns["sentiment_scan"](symbols=["600000", "000001"])
        self.assertEqual(result["count"], 2)
        self.assertIs(result["market_rank_available"], False)
        self.assertNotIn("PRIVATE_MARKER", str(result))

    def test_batch_matches_provider_code_prefix(self):
        rank = {"代码": "SH600000", "当前排名": 1}
        ns = {"datetime": datetime,
              "_ak_sentiment_detail": lambda code: {"symbol": code},
              "_ak_sentiment_market_rank": lambda: [rank]}
        functions_from(BASE / "gl_analytics.py", ["sentiment_scan"], ns)
        result = ns["sentiment_scan"](symbols=["600000", "000001"])
        self.assertEqual(result["results"][0]["市场人气排名"], rank)
        self.assertNotIn("市场人气排名", result["results"][1])

class SentimentRankDispatchTests(unittest.TestCase):
    def dispatch(self, records=None, error=None):
        import io
        import json
        from contextlib import redirect_stdout
        from unittest.mock import patch
        import main as gl
        output = io.StringIO()
        request = io.StringIO(json.dumps({"command": "sentiment_rank"}) + "\n")
        with patch.object(gl, "_ak_sentiment_market_rank",
                          return_value=records, side_effect=error) as fetch, \
                patch.object(gl.sys, "stdin", request), redirect_stdout(output):
            gl.main()
        fetch.assert_called_once()
        return json.loads(output.getvalue())

    def test_counts_and_records_preserved(self):
        for count in (0, 2, 100):
            with self.subTest(count=count):
                records = [{"代码": "SH%06d" % (600000 + i)}
                           for i in range(count)]
                envelope = self.dispatch(records)
                self.assertEqual(envelope["status"], "success")
                self.assertEqual(envelope["result"]["count"], count)
                self.assertEqual(envelope["result"]["records"], records)

    def test_source_failure_is_explicit_business_error(self):
        envelope = self.dispatch(error=ValueError("PRIVATE_MARKER"))
        self.assertEqual(envelope["status"], "success")
        result = envelope["result"]
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "sentiment_rank_unavailable")
        self.assertIs(result["coverage_complete"], False)
        self.assertNotIn("count", result)
        self.assertNotIn("records", result)
        self.assertNotIn("PRIVATE_MARKER", str(envelope))

if __name__ == "__main__":
    unittest.main()