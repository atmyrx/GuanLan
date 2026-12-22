"""Transport and error privacy; synthetic credentials, mocked requests."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]

class UpstreamErrorPrivacyTests(unittest.TestCase):
    def fixture(self, response=None, exception=None):
        post = Mock(return_value=SimpleNamespace(
            json=lambda: response, raise_for_status=lambda: None),
            side_effect=exception)
        logs = []
        ns = {"TUSHARE_TOKEN": "SYNTHETIC_PRIVATE_MARKER",
              "_req": SimpleNamespace(post=post), "log": logs.append}
        functions_from(BASE/"gl_datahub.py", ["_tushare_api"], ns)
        return ns, post, logs

    def test_success_uses_https_without_http_fallback(self):
        ns, post, _ = self.fixture({"code": 0, "data": {"items": []}})
        self.assertEqual(ns["_tushare_api"]("daily", {}), {"items": []})
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], "https://api.tushare.pro")

    def test_upstream_message_never_echoed(self):
        ns, _, logs = self.fixture({
            "code": -1, "msg": "SYNTHETIC_PRIVATE_MARKER"})
        self.assertIsNone(ns["_tushare_api"]("daily", {}))
        self.assertTrue(logs)
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", str(logs))

    def test_transport_exception_never_echoed_or_retried_over_http(self):
        ns, post, logs = self.fixture(
            exception=RuntimeError("SYNTHETIC_PRIVATE_MARKER"))
        self.assertIsNone(ns["_tushare_api"]("daily", {}))
        post.assert_called_once()
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", str(logs))

    def test_quote_exception_returns_controlled_error(self):
        ns = {"_sina_realtime": Mock(
            side_effect=RuntimeError("SYNTHETIC_PRIVATE_MARKER"))}
        functions_from(BASE/"gl_datahub.py", ["get_realtime_quote"], ns)
        result = ns["get_realtime_quote"]("600000")
        self.assertIn("error", result)
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", str(result))

if __name__ == "__main__":
    unittest.main()