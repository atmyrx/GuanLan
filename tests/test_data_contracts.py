"""Offline data contracts; no production imports or writes."""
import unittest
from pathlib import Path
from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]


class DataContracts(unittest.TestCase):
    def test_moneyflow_preserves_distinct_metrics(self):
        fields = ["ts_code", "trade_date", "buy_sm_amount", "sell_sm_amount",
                  "buy_md_amount", "sell_md_amount",
                  "buy_lg_amount", "sell_lg_amount",
                  "buy_elg_amount", "sell_elg_amount", "net_mf_amount"]
        payload = {"fields": fields,
                   "items": [["002911.SZ", "20261016", 10, 20, 30, 40,
                              100, 60, 200, 120, -500]]}
        from datetime import datetime
        ns = {"datetime": datetime, "_ts_code": lambda s: s + ".SZ",
              "_tushare_api": lambda *a: payload,
              "log": lambda *a: None}
        functions_from(BASE / "gl_datahub.py", ["get_capital_flow"], ns)
        result = ns["get_capital_flow"]("002911")
        row = result["latest_flow"]
        # Strategy proxy: large + extra-large net amounts, NOT L2 net_mf.
        self.assertEqual(row.get("主力净流入"), 120)
        self.assertEqual(row.get("主动买卖净流入"), -500)
        self.assertEqual(result.get("flow_definition"),
                         "large_plus_extra_large_net")
        self.assertEqual(result.get("_source"), "Tushare")

    def test_oversized_batch_is_explicit_error_before_work(self):
        calls = []
        ns = {"stock_screen": lambda s: calls.append(s),
              "_generate_fv_hash": lambda: "test"}
        functions_from(BASE / "gl_screening.py", ["batch_screen"], ns)
        symbols = ["%06d" % n for n in range(600000, 600031)]
        result = ns["batch_screen"](
            symbols, with_flow=False, with_exemption=False)
        self.assertEqual(result.get("status"), "error", result)
        self.assertEqual(result.get("requested_count"), 31)
        self.assertEqual(result.get("max_batch"), 30)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()