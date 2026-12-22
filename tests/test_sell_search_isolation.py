import os
import sys
import tempfile
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sell_check_command
import sell_search_runner
from sell_check_service import _event_check


class SellSearchIsolation(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()

    def test_timeout_reaps_actual_local_process(self):
        # The Tavily argv shape is runtime + script, so Python can stand in
        # for Node without contacting a provider or needing a real API key.
        directory = self.root / "TavilySearch"
        directory.mkdir()
        (directory / "TavilySearch.js").write_text(
            "import sys, time\n"
            "sys.stdin.read()\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        runner = sell_search_runner.make_runner(
            self.root, sys.executable, {"TavilySearch": "fixture-only"}
        )
        children = []
        original = sell_search_runner.subprocess.Popen

        def track(*args, **kwargs):
            child = original(*args, **kwargs)
            children.append(child)
            return child

        with patch.object(sell_search_runner.subprocess, "Popen", side_effect=track):
            result = runner("TavilySearch", {"query": "fixture"}, deadline=monotonic() + 3)
        self.assertEqual(result["status"], "timeout", result)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].poll(), "timed-out worker was still running")

    def test_worker_gets_only_its_approved_key(self):
        directory = self.root / "TavilySearch"
        directory.mkdir()
        (directory / "TavilySearch.js").write_text(
            "import json, os, sys\n"
            "sys.stdin.read()\n"
            "print(json.dumps({'status':'success', 'result': {\n"
            "    'own_key': os.environ.get('TavilyKey') == 'fixture-only',\n"
            "    'other_key': 'YouSearchKey' in os.environ,\n"
            "    'host_secret': 'GUANLAN_TEST_HOST_SECRET' in os.environ,\n"
            "}}))\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"GUANLAN_TEST_HOST_SECRET": "not-for-worker"}):
            runner = sell_search_runner.make_runner(
                self.root, sys.executable,
                {"TavilySearch": "fixture-only", "YouSearch": "other-fixture-key"},
            )
            result = runner("TavilySearch", {"query": "fixture"}, deadline=monotonic() + 8)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["reply"]["result"],
                         {"own_key": True, "other_key": False, "host_secret": False})

    def test_cache_reuses_only_leads_and_forced_failure_does_not_fall_back(self):
        calls = []
        failed = False

        def run(provider, payload, *, deadline):
            calls.append(provider)
            if failed:
                return {"status": "error"}
            return {"status": "ok", "reply": {"status": "success", "result": {
                "content": [{"type": "text", "text":
                             "### 参考来源\n1. [样本标题](<https://example.org/a>)\n"}],
            }}}

        def check(force=False):
            return _event_check(
                "600000", "样本公司", run, self.root, force,
                deadline=monotonic() + 60, clock=monotonic,
            )

        first = check()
        self.assertEqual(first["status"], "leads", first)
        self.assertEqual(first["cache"], "miss")
        second = check()
        self.assertEqual(second["cache"], "hit")
        self.assertEqual(second["leads"][0]["verification"], "unverified_search_lead")
        self.assertEqual(calls, ["YouSearch"])
        failed = True
        refreshed = check(force=True)
        self.assertEqual(refreshed["status"], "unverified", refreshed)
        self.assertNotIn("leads", refreshed)
        self.assertEqual(calls, ["YouSearch", "YouSearch", "TavilySearch"])

    def test_unconfigured_search_does_not_create_cache(self):
        self.assertEqual(sell_check_command._search_dependencies(self.root, {}), (None, None))
        self.assertFalse((self.root / ".sell-event-cache").exists())

    def test_vsearch_cite_lines_extract_unverified_leads(self):
        from sell_event_evidence import inspect_search_reply
        text = (
            "## VSearch 检索报告\n\n"
            "**API 自动引证来源 (已解析真实URL):**\n"
            "[cite: 1] 英伟达新架构发布会引发覆铜板产业链关注: https://example.org/nvda-ccl\n"
            "[cite: 2] 行业政策解读: https://example.org/policy\n"
        )
        parsed = inspect_search_reply("VSearch", text, deadline=monotonic() + 10)
        self.assertEqual(parsed["status"], "leads", parsed)
        self.assertEqual(len(parsed["leads"]), 2)
        self.assertEqual(parsed["leads"][0]["verification"], "unverified_search_lead")
        self.assertEqual(parsed["leads"][0]["url"], "https://example.org/nvda-ccl")
        failed = inspect_search_reply("VSearch", "[搜索失败] HTTP 401", deadline=monotonic() + 10)
        self.assertEqual(failed["status"], "unverified_leads")


if __name__ == "__main__":
    unittest.main()