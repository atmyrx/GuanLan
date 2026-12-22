import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import gl_ablation_research as ar
import gl_research_history as rh


def _weekdays(end_str: str, count: int) -> list[str]:
    d = datetime.strptime(end_str, "%Y%m%d").date()
    out = []
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return sorted(out)


class TestBatch6ResearchAndAblation(unittest.TestCase):
    def test_sqlite_schema_ingest_and_bundle_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = Path(td)
            md = plugin / "market_data"
            md.mkdir()
            days = _weekdays("20261218", 5)
            for idx, d in enumerate(days):
                doc = {
                    "_meta": {"trade_date": d, "rows": 1},
                    "fields": ["ts_code", "open", "high", "low", "close", "pre_close", "vol", "amount"],
                    "items": [["000001.SZ", 10.0, 10.5, 9.8, 10.0 + idx * 0.1, 10.0, 1000.0, 60000.0]],
                }
                (md / f"kline_daily_{d}.json").write_text(json.dumps(doc), encoding="utf-8")

            conn = rh.init_db(md / rh.DB_FILENAME)
            info1 = rh.ingest_local_snapshots(conn, md)
            info2 = rh.ingest_local_snapshots(conn, md)
            conn.execute("INSERT INTO daily_basic VALUES (?, '000001.SZ', 500000, 400000, 10.0, 1.2)", (days[-1],))
            conn.execute("INSERT INTO moneyflow VALUES (?, '000001.SZ', 1200.0)", (days[-1],))
            conn.execute("INSERT INTO hs300_daily VALUES (?, 4000, 4010, 3990, 4005, 3995, 0.25)", (days[-1],))
            conn.commit()
            conn.close()

            self.assertEqual(info1["ingested_daily_days"], 5)
            self.assertEqual(info2["ingested_daily_days"], 0)  # idempotent fetch_log

            bundle = rh.load_research_bundle(plugin, start_date=days[0], end_date=days[-1])
            self.assertEqual(len(bundle["days"]), 5)
            self.assertIn("000001.SZ", bundle["bars_by_day"][-1])
            self.assertEqual(bundle["mf_by_day"][-1]["000001.SZ"], 1200.0)
            self.assertEqual(bundle["hs300_by_day"][days[-1]], 4005)

    def test_three_proof_policy_gates(self):
        self.assertTrue(ar._passes_bear_policy("none", False, False, False))
        self.assertFalse(ar._passes_bear_policy("stop_new", True, True, True))
        self.assertTrue(ar._passes_bear_policy("proof_sector", True, False, False))
        self.assertFalse(ar._passes_bear_policy("proof_sector", False, True, True))
        self.assertTrue(ar._passes_bear_policy("proof_rs20_ma", False, True, False))
        self.assertTrue(ar._passes_bear_policy("proof_moneyflow", False, False, True))
        self.assertTrue(ar._passes_bear_policy("proof_sector_rs", True, True, False))
        self.assertFalse(ar._passes_bear_policy("proof_sector_rs", True, False, True))
        self.assertTrue(ar._passes_bear_policy("proof_all_3", True, True, True))
        self.assertFalse(ar._passes_bear_policy("proof_all_3", True, True, False))

    def test_ablation_precompute_and_random_matched_reproducible(self):
        days = _weekdays("20261218", 80)
        bars_by_day = []
        basic_by_day = []
        mf_by_day = []
        hs_map = {}
        offsets = [0.0, 0.012, 0.002, -0.016, 0.006]

        for i, d in enumerate(days):
            c = 15.0 * (1.002 ** i) * (1.0 + offsets[i % 5])
            pc = bars_by_day[i - 1]["600001.SH"][3] if i > 0 else 15.0
            amt = 90000.0 if (i % 2 == 0) else 70000.0
            bars_by_day.append({"600001.SH": (pc, max(pc, c) * 1.005, min(pc, c) * 0.995, c, pc, 5000.0, amt)})
            basic_by_day.append({"600001.SH": (500000.0, 450000.0, 15.0, 1.8)})
            mf_by_day.append({"600001.SH": 500.0})
            # Falling HS300 ensures bear regime after day 60
            hs_map[d] = 4500.0 * (0.997 ** i)

        bundle = {
            "days": days,
            "day_index": {d: i for i, d in enumerate(days)},
            "bars_by_day": bars_by_day,
            "basic_by_day": basic_by_day,
            "mf_by_day": mf_by_day,
            "hs300_by_day": hs_map,
            "stock_to_l1": {"600001.SH": "801010.SI"},
            "l1_codes": ["801010.SI"],
        }
        pre = ar.precompute_3y_features(bundle, start_day=days[62], end_day=days[-1])

        r_stop = ar.simulate(bundle, pre, initial_capital=100000, bear_policy="stop_new", start_day=days[62], end_day=days[-1])
        r_p3 = ar.simulate(bundle, pre, initial_capital=100000, bear_policy="proof_all_3", start_day=days[62], end_day=days[-1])
        self.assertEqual(r_stop["filled_buys"], 0)
        self.assertGreaterEqual(r_stop["skipped_bear"], 1)
        self.assertGreaterEqual(r_p3["bear_passed"], 1)
        self.assertGreaterEqual(r_p3["final_equity"], 0.0)

        # Deterministic random_matched reproducibility
        mc1 = ar.simulate(bundle, pre, bear_policy="random_matched", random_seed=42, random_pass_rate=0.5, start_day=days[62], end_day=days[-1])
        mc2 = ar.simulate(bundle, pre, bear_policy="random_matched", random_seed=42, random_pass_rate=0.5, start_day=days[62], end_day=days[-1])
        self.assertEqual(mc1["final_equity"], mc2["final_equity"])
        self.assertEqual(mc1["filled_buys"], mc2["filled_buys"])

        # RSI cap strictly tightens signal count
        r60 = ar.simulate(bundle, pre, bear_policy="none", rsi_cap=50.0, start_day=days[62], end_day=days[-1])
        r_none = ar.simulate(bundle, pre, bear_policy="none", rsi_cap=None, start_day=days[62], end_day=days[-1])
        self.assertLessEqual(r60["signals_total"], r_none["signals_total"])


if __name__ == "__main__":
    unittest.main()
