"""Preserve upstream quote timestamps; never substitute local fetch time."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class QuoteSourceTimestampTests(unittest.TestCase):
    def namespace(self, include_timestamp=True):
        fields = [""] * (32 if include_timestamp else 10)
        fields[0:6] = ["TEST", "10", "10", "10", "10.2", "9.8"]
        fields[8:10] = ["1000", "10000"]
        if include_timestamp:
            fields[30:32] = ["2026-10-16", "14:59:58"]
        response = SimpleNamespace(
            text='var hq_str_sh600000="' + ",".join(fields) + '";')
        ns = {
            "_req": SimpleNamespace(get=Mock(return_value=response)),
            "_sina_prefix": lambda symbol: "sh" + symbol,
            "time": SimpleNamespace(sleep=lambda *a: None),
            "_tencent_batch_quotes": Mock(
                side_effect=AssertionError("unexpected fallback")),
        }
        functions_from(
            BASE / "gl_datahub.py", ["_sina_realtime", "_sina_batch_quotes"], ns)
        return ns

    def test_single_quote_retains_actual_source_timestamp(self):
        result = self.namespace()["_sina_realtime"]("600000")
        self.assertEqual(result.get("时间戳"), "2026-10-16 14:59:58")
        self.assertEqual(result.get("source"), "sina")

    def test_batch_quote_retains_actual_source_timestamp(self):
        results = self.namespace()["_sina_batch_quotes"](["600000"])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].get("时间戳"), "2026-10-16 14:59:58")
        self.assertEqual(results[0].get("source"), "sina")

    def test_missing_timestamp_is_explicitly_unknown(self):
        for function in ("_sina_realtime", "_sina_batch_quotes"):
            with self.subTest(function=function):
                ns = self.namespace(include_timestamp=False)
                result = (ns[function](["600000"])[0]
                          if function == "_sina_batch_quotes"
                          else ns[function]("600000"))
                self.assertIn("时间戳", result)
                self.assertIsNone(result["时间戳"])

if __name__ == "__main__":
    unittest.main()