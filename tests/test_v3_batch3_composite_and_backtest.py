import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import gl_analytics
import gl_datahub
import gl_event_backtest as ebt
import sw_composite
import sw_sessions


def _make_weekdays(end_str: str, count: int) -> list[str]:
    d = datetime.strptime(end_str, "%Y%m%d").date()
    days = []
    while len(days) < count:
        if d.weekday() < 5:
            days.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return sorted(days)


def _mock_trade_cal(api_name, params, fields):
    if api_name != "trade_cal":
        raise AssertionError(f"unexpected api: {api_name}")
    start = datetime.strptime(params["start_date"], "%Y%m%d").date()
    end = datetime.strptime(params["end_date"], "%Y%m%d").date()
    items = []
    cur = start
    while cur <= end:
        items.append([cur.strftime("%Y%m%d"), 1 if cur.weekday() < 5 else 0])
        cur += timedelta(days=1)
    return {"fields": ["cal_date", "is_open"], "items": items}


def _write_daily(md: Path, day: str, rows: list[list]):
    doc = {
        "_meta": {"trade_date": day, "rows": len(rows)},
        "fields": ["ts_code", "open", "high", "low", "close", "pre_close", "vol", "amount"],
        "items": rows,
    }
    (md / f"kline_daily_{day}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


class TestSwCompositeAndFallback(unittest.TestCase):
    def test_composite_31x22_filters_suspension_and_outlier_and_passes_session_matrix(self):
        with tempfile.TemporaryDirectory() as td:
            md = Path(td)
            days = _make_weekdays("20261218", 22)
            industries = [[f"8010{i:02d}.SI", f"行业{i}"] for i in range(1, 32)]
            members = {}
            for i, (code, _) in enumerate(industries, 1):
                members[code] = [f"{i:06d}.SZ", f"{i+100:06d}.SZ", f"{i+200:06d}.SZ"]

            for di, day in enumerate(days):
                rows = []
                for i in range(1, 32):
                    # Stock 1: steady +1% daily via pre_close ratio (ignores any adj_factor cliff)
                    # Stock 2: suspended (vol=0) with fake +50% price -> must be ignored
                    # Stock 3: extreme outlier (+40% daily) -> must be ignored
                    pc = 10.0 if di == 0 else 10.0 * (1.01 ** (di - 1))
                    # Simulate ex-dividend cliff on day 10 where raw close drops half but pre_close is halved too
                    if i == 1 and di == 10:
                        rows.append([f"{i:06d}.SZ", 5.05, 5.1, 5.0, 5.05, 5.0, 1000.0, 5000.0])
                    else:
                        rows.append([f"{i:06d}.SZ", pc * 1.01, pc * 1.02, pc, pc * 1.01, pc, 1000.0, 5000.0])
                    rows.append([f"{i+100:06d}.SZ", 10.0, 15.0, 10.0, 15.0, 10.0, 0.0, 0.0])
                    rows.append([f"{i+200:06d}.SZ", 10.0, 14.5, 10.0, 14.0, 10.0, 1000.0, 5000.0])
                _write_daily(md, day, rows)

            histories = sw_composite.build_sw_composite_histories(md, industries, members, tail_n=22)
            self.assertEqual(len(histories), 31)
            self.assertTrue(all(len(h) == 22 for h in histories))
            # Day 0 = 1000.0, each of 21 steps = +1% (outliers & suspended ignored, ex-div cliff ignored!)
            expected_nav = 1000.0 * (1.01 ** 21)
            self.assertAlmostEqual(histories[0][-1]["close"], expected_nav, delta=0.5)

            now = datetime(2026, 12, 18, 18, 0, tzinfo=timezone(timedelta(hours=8)))
            matrix = sw_sessions.session_matrix(industries, histories, _mock_trade_cal, now=now)
            self.assertTrue(matrix["coverage_complete"])
            self.assertEqual(matrix["period_coverage"]["20"], 31)
            self.assertEqual(matrix["data_as_of"], "20261218")

    def test_sector_rotation_and_ranking_fall_back_when_upstream_fails(self):
        industries = [[f"8010{i:02d}.SI", f"行业{i}"] for i in range(1, 32)]
        days = _make_weekdays("20261218", 22)
        comp_histories = [
            [{"date": d, "close": round(1000.0 * (1.002 ** k), 4)} for k, d in enumerate(days)]
            for _ in range(31)
        ]

        def fake_ts(api_name, params, fields):
            if api_name == "index_classify":
                return {"fields": ["index_code", "industry_name"], "items": industries}
            return _mock_trade_cal(api_name, params, fields)

        fixed_now = datetime(2026, 12, 18, 18, 0, tzinfo=timezone(timedelta(hours=8)))
        real_sm = sw_sessions.session_matrix

        def sm_fixed_now(inds, hists, fetch):
            return real_sm(inds, hists, fetch, now=fixed_now)

        with mock.patch.object(gl_analytics, "_tushare_api", side_effect=fake_ts), \
             mock.patch.object(gl_analytics, "_prefetch_sw_histories", side_effect=RuntimeError("upstream down")), \
             mock.patch.object(sw_composite, "load_sw_members", return_value={c: ["000001.SZ"] for c, _ in industries}), \
             mock.patch.object(sw_composite, "build_sw_composite_histories", return_value=comp_histories), \
             mock.patch.object(sw_sessions, "session_matrix", side_effect=sm_fixed_now):
            rot = gl_analytics.sector_rotation()
            self.assertEqual(rot.get("mode"), "full_rotation")
            self.assertEqual(rot.get("source_mode"), "sw2021_constituent_composite")
            self.assertEqual(rot.get("upstream_sw_issue"), "RuntimeError")
            self.assertTrue(rot.get("coverage_complete"))
            self.assertEqual(rot.get("total_sectors"), 31)

        with mock.patch.object(gl_datahub, "_tushare_api", side_effect=fake_ts), \
             mock.patch.object(gl_datahub, "_prefetch_sw_histories", side_effect=RuntimeError("upstream down")), \
             mock.patch.object(sw_composite, "load_sw_members", return_value={c: ["000001.SZ"] for c, _ in industries}), \
             mock.patch.object(sw_composite, "build_sw_composite_histories", return_value=comp_histories), \
             mock.patch.object(sw_sessions, "session_matrix", side_effect=sm_fixed_now):
            rnk = gl_datahub._sector_ranking_unbounded()
            self.assertEqual(rnk.get("source_mode"), "sw2021_constituent_composite")
            self.assertEqual(rnk.get("upstream_sw_issue"), "RuntimeError")
            self.assertTrue(rnk.get("coverage_complete"))
            self.assertTrue(rnk.get("full_window_complete"))


def _zigzag_uptrend_close(base: float, i: int) -> float:
    # Mild upward drift with periodic small pullbacks so MA5 > MA20 > MA60, close > MA5, and RSI6 ~= 58 <= 65
    wave = (i % 5)
    offsets = [0.0, 0.012, 0.002, -0.016, 0.006]
    return base * (1.002 ** i) * (1.0 + offsets[wave])


class TestEventBacktestMechanics(unittest.TestCase):
    def _make_bundle(self, days, bars_by_day, mv_wan=500000.0):
        basic = {d: {c: (mv_wan, 15.0) for c in bars_by_day[i]} for i, d in enumerate(days)}
        hs = {d: 4000.0 for d in days}
        return ebt.MarketBundle(
            days=days,
            day_index={d: i for i, d in enumerate(days)},
            bars_by_day=bars_by_day,
            basic_by_day=basic,
            hs300_by_day=hs,
            stock_to_l1={"000001.SZ": "801010.SI"},
            l1_codes=["801010.SI"],
            l1_to_stocks={"801010.SI": ["000001.SZ"]},
        )

    def _build_trend_warmup(self, days, base: float, count: int) -> list[dict]:
        bars = []
        for i in range(count):
            c = _zigzag_uptrend_close(base, i)
            pc = bars[i - 1]["000001.SZ"][3] if i > 0 else base
            amt = 300000.0 if i == count - 1 else 200000.0
            bars.append({"000001.SZ": (pc, max(pc, c) * 1.005, min(pc, c) * 0.995, c, pc, 10000.0, amt)})
        return bars

    def test_fees_min_5_cny(self):
        self.assertAlmostEqual(ebt.calc_buy_fee(1000.0), 5.0 + 0.01, places=4)
        self.assertAlmostEqual(ebt.calc_sell_fee(1000.0), 5.0 + 0.5 + 0.01, places=4)

    def test_skipped_cash_keeps_cash_non_negative(self):
        # 63 warmup days + 5 trade days, stock price ~60 -> 1 lot = 6000 > cash 2000
        days = _make_weekdays("20261218", 68)
        bars = self._build_trend_warmup(days, 50.0, 63)
        for i in range(63, len(days)):
            pc = bars[i - 1]["000001.SZ"][3]
            c = _zigzag_uptrend_close(50.0, i)
            bars.append({"000001.SZ": (pc, max(pc, c) * 1.005, min(pc, c) * 0.995, c, pc, 10000.0, 300000.0)})
        bundle = self._make_bundle(days, bars)
        res = ebt.run_backtest(
            bundle,
            initial_capital=2000.0,
            strategy_mode="trend",
            weak_market_policy="none",
            start_day=days[62],
            end_day=days[-1],
        )
        self.assertGreaterEqual(res["metrics"]["final_equity"], 0.0)
        self.assertGreaterEqual(res["denominators"]["skipped_cash"], 1)
        self.assertEqual(res["denominators"]["filled_buys"], 0)

    def test_ex_dividend_drop_does_not_trigger_fake_stop_loss(self):
        # Price enters on day 63 open; on day 64 undergoes 2:1 split (raw price halves, pre_close halves!)
        days = _make_weekdays("20261218", 70)
        bars = self._build_trend_warmup(days, 20.0, 63)
        for i in range(63, len(days)):
            prev_raw = bars[i - 1]["000001.SZ"][3]
            pc = prev_raw * 0.5 if i == 64 else prev_raw
            c = pc * 1.001
            bars.append({"000001.SZ": (pc, c * 1.002, pc * 0.999, c, pc, 10000.0, 300000.0)})
        bundle = self._make_bundle(days, bars)
        res = ebt.run_backtest(
            bundle,
            initial_capital=100000.0,
            strategy_mode="trend",
            weak_market_policy="none",
            exit_mode="fixed_15",
            start_day=days[62],
            end_day=days[-1],
        )
        stop_trades = [t for t in res["trades_sample"] if t["reason"] == "stop_loss"]
        self.assertEqual(stop_trades, [])
        self.assertEqual(res["denominators"]["filled_buys"], 1)
        self.assertGreaterEqual(res["denominators"]["ex_right_adjustments"], 1)
        self.assertGreater(res["metrics"]["final_equity"], 99000.0)

    def test_limit_up_buy_skip_and_limit_down_sell_defer(self):
        days = _make_weekdays("20261218", 68)
        bars = self._build_trend_warmup(days, 10.0, 63)
        for i in range(63, len(days)):
            pc = bars[i - 1]["000001.SZ"][3]
            if i == 63:
                lu = round(pc * 1.10, 2)
                bars.append({"000001.SZ": (lu, lu, lu, lu, pc, 10000.0, 300000.0)})
            else:
                bars.append({"000001.SZ": (pc, pc, pc, pc, pc, 10000.0, 200000.0)})
        bundle = self._make_bundle(days, bars)
        res_lu = ebt.run_backtest(
            bundle, initial_capital=100000.0, strategy_mode="trend",
            weak_market_policy="none", start_day=days[62], end_day=days[64]
        )
        self.assertGreaterEqual(res_lu["denominators"]["skipped_limit_up"], 1)
        self.assertEqual(res_lu["denominators"]["filled_buys"], 0)

        # Now test limit-down sell defer: enter cleanly on day 63, plunge -10% on day 64 (triggers stop), locked limit-down on day 65
        bars2 = self._build_trend_warmup(days, 10.0, 63)
        for i in range(63, len(days)):
            pc = bars2[i - 1]["000001.SZ"][3]
            if i == 63:
                bars2.append({"000001.SZ": (pc, pc * 1.005, pc * 0.995, pc * 1.002, pc, 10000.0, 200000.0)})
            elif i == 64:
                c = round(pc * 0.90, 2)
                bars2.append({"000001.SZ": (pc, pc, c, c, pc, 10000.0, 200000.0)})
            elif i == 65:
                ld = round(pc * 0.90, 2)
                bars2.append({"000001.SZ": (ld, ld, ld, ld, pc, 10000.0, 200000.0)})
            else:
                bars2.append({"000001.SZ": (pc, pc, pc, pc, pc, 10000.0, 200000.0)})
        bundle2 = self._make_bundle(days, bars2)
        res_ld = ebt.run_backtest(
            bundle2, initial_capital=100000.0, strategy_mode="trend",
            weak_market_policy="none", start_day=days[62], end_day=days[66]
        )
        self.assertEqual(res_ld["denominators"]["filled_buys"], 1)
        self.assertGreaterEqual(res_ld["denominators"]["deferred_limit_down"], 1)

    def test_partial_sell_preserves_remaining_shares(self):
        # Verify crowding_partial sells 50% and keeps the remaining 50% open!
        days = _make_weekdays("20261218", 72)
        bars = self._build_trend_warmup(days, 10.0, 63)
        for i in range(63, len(days)):
            pc = bars[i - 1]["000001.SZ"][3]
            if i == 63:
                c = pc * 1.005
            elif i <= 68:
                c = pc * 1.035  # Sharp rally triggers RSI6 >= 70 & gain >= 6%
            else:
                c = pc * 1.001  # Gentle hold so remaining 50% stays open
            bars.append({"000001.SZ": (pc, c * 1.005, pc * 0.995, c, pc, 10000.0, 300000.0)})
        bundle = self._make_bundle(days, bars)
        res = ebt.run_backtest(
            bundle, initial_capital=100000.0, strategy_mode="trend",
            weak_market_policy="none", exit_mode="crowding_partial",
            start_day=days[62], end_day=days[-1],
        )
        partial_trades = [t for t in res["trades_sample"] if t["reason"] == "crowding_partial_50"]
        self.assertGreaterEqual(len(partial_trades), 1)
        self.assertEqual(res["metrics"]["open_positions_end"], 1)

    def test_t1_sell_lock_blocks_same_day_exit(self):
        days = _make_weekdays("20261218", 66)
        bars = self._build_trend_warmup(days, 10.0, 63)
        for i in range(63, len(days)):
            pc = bars[i - 1]["000001.SZ"][3]
            if i == 63:
                # Bought at open pc, plunges -10% intraday -> stop signal only queued at close for day 64!
                c = round(pc * 0.90, 2)
                bars.append({"000001.SZ": (pc, pc, c, c, pc, 10000.0, 200000.0)})
            else:
                bars.append({"000001.SZ": (pc, pc, pc, pc, pc, 10000.0, 200000.0)})
        bundle = self._make_bundle(days, bars)
        res = ebt.run_backtest(
            bundle, initial_capital=100000.0, strategy_mode="trend",
            weak_market_policy="none", start_day=days[62], end_day=days[65],
        )
        self.assertEqual(res["denominators"]["filled_buys"], 1)
        self.assertEqual(res["metrics"]["closed_trades"], 1)
        t = res["trades_sample"][0]
        # Exact T+1 open exit verified (2026-12-23).
        self.assertEqual(t["exit_day"], days[64])
        self.assertEqual(t["hold_days"], 1)


if __name__ == "__main__":
    unittest.main()
