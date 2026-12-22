"""Batch 15 regressions: disk-IO amplification, cliff immunity, and temp-file hygiene."""
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from test_pr_regressions import functions_from

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import gl_breadth
import gl_left_pool
import gl_research_history
import kline_archive
import ledger_io


class Batch15FinaCheckTests(unittest.TestCase):
    def _setup_fina_env(self, tmp_path, codes):
        src_day = (date.today() - timedelta(days=1)).strftime("%Y%m%d")
        today = date.today().strftime("%Y%m%d")
        src = tmp_path / f"screened_{src_day}_circ80.json"
        src.write_text(
            json.dumps(
                {
                    "_meta": {"trade_date": src_day},
                    "items": [{"ts_code": c} for c in codes],
                }
            ),
            encoding="utf-8",
        )
        return src_day, today

    def _run_fina(self, tmp_path, codes, fetch_side_effect):
        src_day, today = self._setup_fina_env(tmp_path, codes)
        valid_fina = {
            "fields": [
                "ts_code", "ann_date", "end_date", "roe",
                "debt_to_assets", "op_of_gr", "netprofit_margin",
            ],
            "items": [],
        }

        def fake_fetch(_api, code):
            res = fetch_side_effect(code)
            if res is None:
                return None
            return {**valid_fina, "items": [[code, src_day, "20251231", 12.0, 40.0, 10.0, 10.0]]}

        def fake_api(endpoint, params, _fields):
            if endpoint == "cashflow":
                return {
                    "fields": [
                        "ts_code", "ann_date", "f_ann_date", "end_date",
                        "report_type", "n_cashflow_act", "net_profit",
                    ],
                    "items": [[params["ts_code"], src_day, src_day, "20251231", "1", 100.0, 100.0]],
                }
            raise AssertionError(f"unexpected endpoint: {endpoint}")

        ns = {
            "sys": sys,
            "json": json,
            "time": __import__("time"),
            "datetime": datetime,
            "DATA_DIR": tmp_path,
            "FIN_SET": {"银行"},
            "PACING": 0.0,
            "_get_api": lambda: fake_api,
            "load_industry_map": lambda _api, refresh=False: {
                c: {"name": c, "industry": "其他"} for c in codes
            },
            "fetch_fina": fake_fetch,
            "judge": lambda *a, **kw: {"verdict": "pass", "reason": "ok"},
        }
        functions_from(BASE / "fina_check.py", ["_main_unlocked", "main"], ns)
        writes = []
        orig_atomic = ledger_io.atomic_write_bytes

        def counting_write(path, data):
            writes.append(Path(path).name)
            return orig_atomic(path, data)

        with patch.object(ledger_io, "atomic_write_bytes", side_effect=counting_write):
            with patch.object(sys, "argv", ["fina_check.py", today, "--source-date", src_day]):
                with contextlib.redirect_stdout(io.StringIO()):
                    try:
                        ns["main"]()
                        exit_code = 0
                    except SystemExit as exc:
                        exit_code = exc.code
        return today, exit_code, writes

    def test_batched_checkpoint_and_transient_retry_recovery(self):
        codes = [f"6000{i:02d}.SH" for i in range(30)]
        attempts = {}

        def flaky_fetch(code):
            attempts[code] = attempts.get(code, 0) + 1
            if code == "600005.SH" and attempts[code] == 1:
                return None
            return True

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            today, exit_code, writes = self._run_fina(tmp_path, codes, flaky_fetch)
            self.assertEqual(exit_code, 0)
            self.assertEqual(attempts["600005.SH"], 2)
            ckpt_writes = [w for w in writes if w.startswith("fina_checkpoint_")]
            self.assertLessEqual(len(ckpt_writes), 2, ckpt_writes)
            policy_dir = tmp_path / "fina_cashflow_v2"
            summary = json.loads((policy_dir / f"fina_summary_{today}.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["export_complete"])
            self.assertEqual(summary["unresolved_codes"], [])
            self.assertEqual(summary["api_fail"], 0)
            exported = (policy_dir / f"fina_passed_{today}.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(exported), 30)

    def test_permanent_api_fail_blocks_export(self):
        codes = ["600000.SH", "600001.SH"]

        def broken_fetch(code):
            return None if code == "600001.SH" else True

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            today, exit_code, _ = self._run_fina(tmp_path, codes, broken_fetch)
            self.assertEqual(exit_code, 1)
            policy_dir = tmp_path / "fina_cashflow_v2"
            self.assertFalse((policy_dir / f"fina_passed_{today}.jsonl").exists())
            summary = json.loads((policy_dir / f"fina_summary_{today}.json").read_text(encoding="utf-8"))
            self.assertFalse(summary["export_complete"])
            self.assertEqual(summary["unresolved_codes"], ["600001.SH"])


class Batch15FunnelCleanupTests(unittest.TestCase):
    def test_funnel_running_flag_cleaned_on_early_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            flag = tmp_path / ".funnel_running_20261016"
            flag.write_text("123", encoding="utf-8")
            run = Mock(return_value={"step": "market_snapshot.py", "ok": False, "error": "boom"})
            ns = dict(
                sys=sys, json=json, date=date, datetime=datetime,
                DATA_DIR=tmp_path, run_step=run,
            )
            functions_from(BASE / "funnel_daily.py", ["main"], ns)
            with patch.object(sys, "argv", ["funnel_daily.py", "20261016"]):
                with contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        ns["main"]()
            self.assertEqual(caught.exception.code, 1)
            self.assertFalse(flag.exists())


class Batch15SqliteIndexTests(unittest.TestCase):
    def test_index_creation_and_unindexed_fallback_equivalence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "research_history_v1.sqlite"
            conn = gl_research_history.init_db(db_path)
            try:
                plan = conn.execute(
                    "EXPLAIN QUERY PLAN SELECT ts_code, pe_ttm, pb FROM daily_basic "
                    "WHERE trade_date <= ? AND ts_code IN (?, ?)",
                    ("20261218", "600000.SH", "000001.SZ"),
                ).fetchall()
                plan_text = " ".join(str(r) for r in plan)
                self.assertIn("USING COVERING INDEX idx_daily_basic_ts_date_cov", plan_text)

                codes = ["600000.SH", "000001.SZ", "600036.SH"]
                rows = []
                d0 = date(2026, 9, 1)
                for offset in range(70):
                    d_str = (d0 + timedelta(days=offset)).strftime("%Y%m%d")
                    for idx, c in enumerate(codes):
                        rows.append((d_str, c, 1000000.0, 900000.0, 10.0 + offset * 0.1 + idx, 1.0 + offset * 0.01))
                conn.executemany(
                    "INSERT INTO daily_basic(trade_date, ts_code, total_mv, circ_mv, pe_ttm, pb) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    rows,
                )
                conn.commit()
            finally:
                conn.close()

            cur_basic = {c: {"pe_ttm": 12.0, "pb": 1.2} for c in codes}
            indexed = gl_left_pool._compute_sqlite_percentiles(db_path, "20261218", set(codes), cur_basic)

            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("DROP INDEX idx_daily_basic_ts_date_cov")
                conn.commit()
            finally:
                conn.close()
            unindexed = gl_left_pool._compute_sqlite_percentiles(db_path, "20261218", set(codes), cur_basic)

            self.assertEqual(indexed, unindexed)
            self.assertEqual(indexed["600000.SH"][2], 70)


class Batch15KlineAndTechCheckTests(unittest.TestCase):
    def _write_day(self, md, d, daily_items, adj_items):
        daily_doc = {
            "_meta": {"trade_date": d},
            "fields": ["ts_code", "close", "pre_close", "vol"],
            "items": daily_items,
        }
        adj_doc = {
            "_meta": {"trade_date": d},
            "fields": ["ts_code", "adj_factor"],
            "items": adj_items,
        }
        (md / f"kline_daily_{d}.json").write_text(json.dumps(daily_doc), encoding="utf-8")
        (md / f"kline_adj_{d}.json").write_text(json.dumps(adj_doc), encoding="utf-8")

    def test_read_pair_window_cap_and_pre_close_cliff_immunity(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = Path(tmp)
            d0 = date(2026, 1, 1)
            all_days = [(d0 + timedelta(days=i)).strftime("%Y%m%d") for i in range(85)]
            prev_a = 10.0
            prev_b = 20.0
            for idx, d in enumerate(all_days):
                # 600000.SH: fake 10x adj_factor restatement cliff on day 40 with unchanged pre_close
                fac_a = 10.0 if idx >= 40 else 1.0
                cl_a = 10.0
                pc_a = prev_a
                prev_a = cl_a

                # 000001.SZ: real 2-for-1 ex-rights on day 50 (pre_close drops from 20 to 10)
                if idx == 50:
                    pc_b = 10.0
                    cl_b = 10.5
                    fac_b = 2.0
                elif idx > 50:
                    pc_b = prev_b
                    cl_b = 10.5
                    fac_b = 2.0
                else:
                    pc_b = prev_b
                    cl_b = 20.0
                    fac_b = 1.0
                prev_b = cl_b

                self._write_day(
                    md, d,
                    [["600000.SH", cl_a, pc_a, 1000.0], ["000001.SZ", cl_b, pc_b, 2000.0]],
                    [["600000.SH", fac_a], ["000001.SZ", fac_b]],
                )

            kline_archive.archive_pair(md, all_days[0])
            (md / f"kline_daily_{all_days[0]}.json").unlink()
            (md / f"kline_adj_{all_days[0]}.json").unlink()
            jd, ja = kline_archive.read_pair(md, all_days[0])
            self.assertEqual(jd, kline_archive.read(md, all_days[0], "daily"))
            self.assertEqual(ja, kline_archive.read(md, all_days[0], "adj"))

            ns = {"DATA_DIR": md, "json": json, "date": date, "MA_FAST": 20, "MA_SLOW": 60}
            functions_from(BASE / "tech_check.py", ["load_matrix", "judge_stock"], ns)
            dates_used, series = ns["load_matrix"](all_days[-1])
            self.assertEqual(len(dates_used), 75)
            self.assertEqual(dates_used[0], all_days[10])

            # Stock A should stay flat at 10.0 adjusted despite 10x adj_factor jump.
            adj_a = [c * f for _, c, f, _ in series["600000.SH"]]
            self.assertTrue(all(abs(v - 10.0) < 1e-6 for v in adj_a), set(adj_a))

            # Stock B should chain pre_close ratio cleanly: 20.0 -> 21.0 after 2:1 split +5%.
            adj_b = [c * f for _, c, f, _ in series["000001.SZ"]]
            self.assertAlmostEqual(adj_b[0], 20.0, places=5)
            self.assertAlmostEqual(adj_b[-1], 21.0, places=5)


class Batch15BreadthCacheTests(unittest.TestCase):
    def test_breadth_cache_hit_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp)
            md = plugin / "market_data"
            md.mkdir()
            d0 = date(2026, 10, 1)
            days = [(d0 + timedelta(days=i)).strftime("%Y%m%d") for i in range(25)]
            for idx, d in enumerate(days):
                doc = {
                    "_meta": {"trade_date": d},
                    "fields": ["ts_code", "close", "pre_close", "vol"],
                    "items": [["600000.SH", 10.0 + idx * 0.1, 10.0 + max(0, idx - 1) * 0.1, 100.0]],
                }
                (md / f"kline_daily_{d}.json").write_text(json.dumps(doc), encoding="utf-8")

            first = gl_breadth.compute_market_breadth(plugin)
            self.assertEqual(first["status"], "ok")
            self.assertTrue((md / ".breadth_cache_v1.json").is_file())

            with patch.object(kline_archive, "read", side_effect=AssertionError("cache missed")):
                second = gl_breadth.compute_market_breadth(plugin)
            self.assertEqual(second, first)

            # Mutate target day file size + mtime -> cache must invalidate.
            target_file = md / f"kline_daily_{days[-1]}.json"
            mutated = json.loads(target_file.read_text(encoding="utf-8"))
            mutated["items"].append(["000001.SZ", 9.0, 10.0, 500.0])
            target_file.write_text(json.dumps(mutated), encoding="utf-8")
            os.utime(target_file, (target_file.stat().st_atime + 2, target_file.stat().st_mtime + 2))

            third = gl_breadth.compute_market_breadth(plugin)
            self.assertEqual(third["sample_stocks"], 2)


class Batch15IdleDiscoverCacheTests(unittest.TestCase):
    def test_node_idle_discover_short_circuit(self):
        script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { withIdleDiscoverCache } = require(process.argv[1]);

(async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'gl-idle-'));
    let nowMs = Date.parse('2026-12-22T02:00:00Z'); // 10:00 CST (slot 0)
    let calls = 0;
    const worker = withIdleDiscoverCache(dir, async () => {
        calls += 1;
        return { status: 'ok', items: [], has_more: false };
    }, { now: () => nowMs });

    await worker({ op: 'discover' });
    assert.equal(calls, 1);

    // Past 310s lease horizon -> verify once more and latch empty cache.
    nowMs += 320000;
    await worker({ op: 'discover' });
    assert.equal(calls, 2);

    // Repeated idle polls with unchanged files & same slot -> zero worker spawns.
    nowMs += 30000;
    const r3 = await worker({ op: 'discover' });
    assert.deepEqual(r3, { status: 'ok', items: [], has_more: false });
    nowMs += 30000;
    await worker({ op: 'discover' });
    assert.equal(calls, 2);

    // Touch watched ledger file -> immediately re-invokes worker.
    fs.writeFileSync(path.join(dir, 'trades.json'), '[]');
    await worker({ op: 'discover' });
    assert.equal(calls, 3);

    // Advance across 15:00 CST retry slot -> immediately re-invokes worker.
    nowMs = Date.parse('2026-12-22T07:01:00Z'); // 15:01 CST (slot 1)
    await worker({ op: 'discover' });
    assert.equal(calls, 4);

    fs.rmSync(dir, { recursive: true, force: true });
    console.log('IDLE_CACHE_OK');
})();
"""
        proc = subprocess.run(
            ["node", "-e", script, str(BASE / "sell_host_command.cjs")],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        self.assertIn("IDLE_CACHE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
