"""Isolated unit tests for #40 index_realtime (dual-source, freshness guard, cold-start)."""
import json
import subprocess
import sys
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_datahub  # noqa: E402
import main  # noqa: E402


TZ_CN = timezone(timedelta(hours=8))


def _make_tencent_line(code, name, price, prev_close, open_p, high, low, amount_wan, ts14):
    fields = [""] * 45
    fields[1] = name
    fields[2] = code[2:]
    fields[3] = str(price)
    fields[4] = str(prev_close)
    fields[5] = str(open_p)
    fields[30] = ts14
    fields[33] = str(high)
    fields[34] = str(low)
    fields[37] = str(amount_wan)
    return f'v_{code}="' + "~".join(fields) + '";'


def _make_sina_line(code, name, open_p, prev_close, price, high, low, amount_yuan, d_str, t_str):
    fields = [""] * 33
    fields[0] = name
    fields[1] = str(open_p)
    fields[2] = str(prev_close)
    fields[3] = str(price)
    fields[4] = str(high)
    fields[5] = str(low)
    fields[9] = str(amount_yuan)
    fields[30] = d_str
    fields[31] = t_str
    return f'var hq_str_{code}="' + ",".join(fields) + '";'


class _FakeResponse:
    def __init__(self, text):
        self.text = text
        self.encoding = "gbk"


class IndexRealtimeTests(unittest.TestCase):
    def test_default_four_indices_tencent_primary(self):
        now = datetime(2026, 12, 7, 11, 20, 0, tzinfo=TZ_CN)
        payload = "\n".join([
            _make_tencent_line("sh000300", "沪深300", 3980.50, 3950.00, 3955.00, 3990.00, 3948.00, 21500000, "20261207111955"),
            _make_tencent_line("sh000001", "上证指数", 3360.20, 3340.00, 3345.00, 3370.00, 3338.00, 34200000, "20261207111955"),
            _make_tencent_line("sz399001", "深证成指", 10850.10, 10800.00, 10810.00, 10900.00, 10780.00, 48500000, "20261207111955"),
            _make_tencent_line("sz399006", "创业板指", 2260.40, 2240.00, 2245.00, 2275.00, 2235.00, 22800000, "20261207111955"),
        ])
        with mock.patch.object(gl_datahub._req, "get", return_value=_FakeResponse(payload)) as m_get:
            res = main.index_realtime(now=now)
        self.assertEqual(m_get.call_count, 1)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["coverage_complete"])
        self.assertTrue(res["all_today"])
        self.assertFalse(res["degraded"])
        self.assertEqual(res["source"], "tencent")
        self.assertNotIn("stale_warning", res)
        self.assertEqual([x["code"] for x in res["indices"]], ["sh000300", "sh000001", "sz399001", "sz399006"])
        hs300 = res["indices"][0]
        self.assertEqual(hs300["price"], 3980.50)
        self.assertEqual(hs300["low"], 3948.00)
        self.assertEqual(hs300["amount_yi"], 2150.0)
        self.assertEqual(hs300["source_timestamp"], "2026-12-07 11:19:55+08:00")
        self.assertTrue(hs300["is_today"])

    def test_sina_fallback_when_tencent_fails_or_partial(self):
        now = datetime(2026, 12, 7, 14, 15, 0, tzinfo=TZ_CN)
        tencent_partial = _make_tencent_line(
            "sh000300", "沪深300", 3980.0, 3950.0, 3955.0, 3990.0, 3948.0, 20000000, "20261207141450"
        )
        sina_missing = _make_sina_line(
            "sh000001", "上证指数", 3345.0, 3340.0, 3360.0, 3370.0, 3338.0, 342000000000, "2026-12-07", "14:14:52"
        )

        def fake_get(url, *args, **kwargs):
            if "qt.gtimg.cn" in url:
                return _FakeResponse(tencent_partial)
            return _FakeResponse(sina_missing)

        with mock.patch.object(gl_datahub._req, "get", side_effect=fake_get):
            res = main.index_realtime(["sh000300", "sh000001"], now=now)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["coverage_complete"])
        self.assertTrue(res["degraded"])
        self.assertEqual(res["source"], "sina+tencent")
        by_code = {x["code"]: x for x in res["indices"]}
        self.assertEqual(by_code["sh000300"]["source"], "tencent")
        self.assertEqual(by_code["sh000001"]["source"], "sina")
        self.assertEqual(by_code["sh000001"]["amount_yi"], 3420.0)
        self.assertEqual(by_code["sh000001"]["source_timestamp"], "2026-12-07 14:14:52+08:00")

    def test_both_sources_fail_returns_unavailable_never_daily_fallback(self):
        now = datetime(2026, 12, 7, 10, 30, 0, tzinfo=TZ_CN)
        with mock.patch.object(gl_datahub._req, "get", side_effect=RuntimeError("network down")):
            res = main.index_realtime(["sh000300"], now=now)
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["error_code"], "index_realtime_unavailable")
        self.assertEqual(res["indices"], [])
        self.assertEqual(res["missing"], ["sh000300"])
        self.assertFalse(res["coverage_complete"])

    def test_previous_day_snapshot_sets_stale_warning(self):
        now = datetime(2026, 12, 7, 8, 50, 0, tzinfo=TZ_CN)
        payload = _make_tencent_line(
            "sh000300", "沪深300", 3950.0, 3940.0, 3942.0, 3960.0, 3930.0, 18000000, "20261204150000"
        )
        with mock.patch.object(gl_datahub._req, "get", return_value=_FakeResponse(payload)):
            res = main.index_realtime(["sh000300"], now=now)
        self.assertEqual(res["status"], "ok")
        self.assertFalse(res["all_today"])
        self.assertFalse(res["indices"][0]["is_today"])
        self.assertIn("stale_warning", res)

    def test_bare_six_digit_code_rejected_to_prevent_stock_collision(self):
        res = main.index_realtime(["000001"])
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "invalid_index_code")

    def test_cold_start_does_not_import_heavy_libraries(self):
        probe = (
            "import json, sys; from unittest import mock; "
            "import main, gl_datahub; "
            "resp = mock.Mock(text='', encoding='gbk'); "
            "p = mock.patch.object(gl_datahub._req, 'get', return_value=resp); "
            "p.start(); res = main.index_realtime(['sh000300']); p.stop(); "
            "loaded = [m for m in ('akshare', 'pandas', 'numpy', 'pandas_ta') if m in sys.modules]; "
            "print(json.dumps({'status': res['status'], 'loaded': loaded}))"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=str(BASE),
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["status"], "unavailable")
        self.assertEqual(data["loaded"], [], f"Heavy libs imported: {data['loaded']}")


if __name__ == "__main__":
    unittest.main()
