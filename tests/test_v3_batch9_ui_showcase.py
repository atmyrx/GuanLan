# -*- coding: utf-8 -*-
"""Batch 9 verification: GuanLan Terminal v3.0 comprehensive showcase & cockpit."""
from __future__ import annotations

import json
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestV3Batch9UiShowcase(unittest.TestCase):
    def test_frontend_static_wiring_and_inline_styles(self) -> None:
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")

        self.assertIn('id="v3-showcase-style"', html)
        self.assertIn('app.js?v=20261226b28', html)
        self.assertIn('data-tab="research"', html)
        self.assertIn('买卖策略与实证', html)
        self.assertIn('id="real-execution-playbook-card"', html)
        self.assertIn('id="paper-execution-board-card"', html)
        self.assertIn('id="strategy-playbook-card"', html)

        required_ids = [
            "real-cockpit-bar",
            "real-swap-card",
            "swap-cur-select",
            "swap-cur-price",
            "swap-cur-shares",
            "swap-cand-symbol",
            "swap-fetch-cand-btn",
            "swap-cand-price",
            "swap-run-btn",
            "real-swap-result",
            "paper-tracks-card",
            "paper-tracks-grid",
            "paper-fee-note",
            "cal-blind-steps",
            "cal-blind-recent-table",
            "cal-six-dim-card",
            "cal-six-dim-grid",
            "market-left-pool-card",
            "market-pool-card",
            "panel-research",
            "research-kpi-grid",
            "research-constitution-grid",
            "chart-ablation-c2",
            "chart-ablation-c5",
            "chart-ablation-c1",
            "chart-ablation-c4",
            "research-c3-table",
            "research-limits",
            "drawer-toggle-ma",
            "drawer-toggle-boll",
            "drawer-rsi",
            "drawer-crowding-box",
        ]
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', html, f"missing id={dom_id} in index.html")

        for token in [
            "renderCockpitBar",
            "runSwapCompare",
            "loadResearch",
            "renderResearch",
            "renderDrawerRsi",
            "target_crowding_review",
            "six_dim_index",
            "blind_eval_recent",
            "track_breakdown",
            "fee_friction",
            "drawerShowMa",
            "drawerShowBoll",
        ]:
            self.assertIn(token, app_js, f"missing token={token} in app.js")

    def test_backend_handlers_isolated_and_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = pathlib.Path(tmp)
            (td / "market_data").mkdir(parents=True)
            (td / "docs").mkdir(parents=True)
            (td / "docs" / "ablation_summary_v1.json").write_text(
                (ROOT / "docs" / "ablation_summary_v1.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )

            (td / "account.json").write_text(
                json.dumps({"available_cash": 50000.0, "total_capital": 100000.0, "updated": "2026-12-20T10:00:00+08:00"}),
                encoding="utf-8",
            )
            (td / "positions.json").write_text(json.dumps({"positions": [], "updated": "2026-12-20T10:00:00+08:00"}), encoding="utf-8")
            (td / "paper_account.json").write_text(
                json.dumps({"available_cash": 80000.0, "paper_capital": 100000.0, "updated": "2026-12-20T10:00:00+08:00"}),
                encoding="utf-8",
            )
            (td / "paper_positions.json").write_text(
                json.dumps({
                    "positions": [{
                        "symbol": "600036",
                        "name": "招商银行",
                        "status": "active",
                        "shares": 200,
                        "cost": 40.0,
                        "group": "exp",
                        "intent": "quality_mispriced",
                    }],
                    "updated": "2026-12-20T10:00:00+08:00",
                }),
                encoding="utf-8",
            )
            (td / "paper_trades.jsonl").write_text(
                "\n".join([
                    json.dumps({"action": "buy", "symbol": "600036", "shares": 200, "group": "exp", "intent": "quality_mispriced", "date": "2026-12-10", "fee": 5.0}),
                    json.dumps({"action": "sell", "symbol": "600000", "shares": 100, "group": "exp", "intent": "trend", "pnl": -120.0, "date": "2026-12-12", "fee": 6.5}),
                ]) + "\n",
                encoding="utf-8",
            )
            (td / "market_data" / "final_pool_20261218.json").write_text(
                json.dumps({"_meta": {"trade_date": "20261218", "final": 12, "l1": 1500}, "items": []}),
                encoding="utf-8",
            )
            (td / "market_data" / "left_pool_20261218.json").write_text(
                json.dumps({
                    "_meta": {
                        "trade_date": "20261218",
                        "short_rebound_count": 3,
                        "quality_mispriced_count": 9,
                        "total": 12,
                        "valuation_basis": "sqlite_3y_pct",
                    },
                    "items": [],
                }),
                encoding="utf-8",
            )
            # Blind eval ledger: one sealed (must redact symbol), one revealed (may show symbol)
            (td / "blind_eval_ledger.jsonl").write_text(
                "\n".join([
                    json.dumps({"sample_id": "be-001", "status": "sealed", "symbol": "600519", "name": "贵州茅台", "sealed_at": "2026-12-19"}),
                    json.dumps({"sample_id": "be-002", "status": "revealed", "symbol": "600036", "name": "招商银行", "sealed_at": "2026-12-01", "revealed_at": "2026-12-18", "i_decision": "keep", "h_decision": "keep", "paired_delta_pct": 1.25}),
                ]) + "\n",
                encoding="utf-8",
            )

            router_path = str(ROOT / "ui_routes.cjs").replace("\\", "/")
            script = f"""
const assert = require('node:assert/strict');
const {{ createGuanLanRouter }} = require({json.dumps(router_path)});
(async () => {{
  const router = createGuanLanRouter({{
    root: {json.dumps(str(td))},
    callTool: async (args) => {{
      if (args.command === 'market_check') {{
        return {{ status: 'success', result: {{ trend: '空头排列', risk_factor: 0.5, market_breadth: {{ status: 'ok', advance_ratio_pct: 32.5 }} }} }};
      }}
      if (args.command === 'self_check') {{
        return {{ status: 'success', result: {{ verdict: 'MATCH', declared_version: '5.0.0', manifest_registered: 38, code_branches: 75 }} }};
      }}
      if (args.command === 'calibration_report') {{
        return {{ status: 'success', result: {{ status: 'ok', six_dim_index: {{ strategy_return: {{ status: 'ready', source: 'mock' }}, independent_judgment: {{ matured_paired_count: 0, verdict: 'INSUFFICIENT_SAMPLE_DESCRIPTIVE_ONLY' }} }} }} }};
      }}
      if (args.command === 'blind_eval') {{
        return {{ status: 'success', result: {{ status: 'ok', verdict: 'INSUFFICIENT_SAMPLE_DESCRIPTIVE_ONLY', funnel: {{ sealed: 2, judged_I: 1, revealed_H: 1 }}, paired_summary: {{ matured_paired_count: 0 }} }} }};
      }}
      if (args.command === 'swap_compare') {{
        const hit = args.params.current_holding.hard_stop_triggered;
        return {{ status: 'success', result: {{ status: 'success', result: {{ recommendation: hit ? 'EXIT_CURRENT_FIRST' : 'SWAP_CANDIDATE', hard_stop_override: hit, horizon_days: args.params.horizon_days, paths: {{ hold_current: {{}}, swap_to_candidate: {{}}, sell_to_cash: {{}} }} }} }} }};
      }}
      return {{ status: 'success', result: {{}} }};
    }}
  }});

  const h = router.handlers;
  const ov = await h.handleOverview({{ query: {{}} }});
  assert.equal(ov.strategy_policy.rsi6_cap, 60);
  assert.equal(ov.strategy_policy.bear_trend_policy, 'stop_new_default');
  assert.equal(ov.strategy_policy.active_battlefield, '空头严停新 · 主攻左侧双轨');
  assert.equal(ov.left_pool_summary.total, 12);
  assert.equal(ov.final_pool_summary.count, 12);
  assert.equal(ov.market_breadth.advance_ratio_pct, 32.5);

  const paper = await h.handlePaper({{ query: {{}} }});
  assert.equal(paper.track_breakdown.quality_mispriced.active_count, 1);
  assert.equal(paper.track_breakdown.trend.trade_count, 1);
  assert.equal(paper.fee_friction.recorded_fee_count, 2);
  assert.equal(paper.fee_friction.total_fee_cny, 11.5);

  const cal = await h.handleCalibration({{ query: {{}} }});
  assert.equal(cal.six_dim_index.strategy_return.status, 'ready');
  assert.equal(cal.blind_eval_recent.length, 2);
  const sealed = cal.blind_eval_recent.find(r => r.sample_id === 'be-001');
  const revealed = cal.blind_eval_recent.find(r => r.sample_id === 'be-002');
  assert.equal(sealed.symbol, null, 'sealed sample must redact symbol');
  assert.equal(sealed.name, null, 'sealed sample must redact name');
  assert.equal(revealed.symbol, '600036');

  const badSwap = await h.handleSwapCompare({{ query: {{ cur_symbol: 'abc', cand_symbol: '600036', cur_price: '10', cur_shares: '100', cand_price: '20' }} }});
  assert.equal(badSwap.__httpStatus, 400);

  const hardSwap = await h.handleSwapCompare({{ query: {{ cur_symbol: '600036', cand_symbol: '600519', cur_price: '40', cur_shares: '200', cand_price: '1400', hard_stop_triggered: '1' }} }});
  assert.equal(hardSwap.comparison.result.recommendation, 'EXIT_CURRENT_FIRST');

  const okSwap = await h.handleSwapCompare({{ query: {{ cur_symbol: '600036', cand_symbol: '600519', cur_price: '40', cur_shares: '200', cand_price: '1400', cur_exp_ret: '1', cand_exp_ret: '10' }} }});
  assert.equal(okSwap.comparison.result.recommendation, 'SWAP_CANDIDATE');

  const res = await h.handleResearch();
  assert.equal(res.constitution.length, 5);
  assert.equal(res.ablation.c2_cycles.windows.length, 4);
  assert.equal(res.ablation.c5_rsi_oos.length, 5);
  assert.equal(res.ablation.c3_exits.length, 6);
  assert.equal(res.ablation.c4_capital_tiers.length, 5);

  // Verify HTTP POST is blocked with 405 on new routes
  const routes = {{}};
  router.mount({{
    all(p, fn) {{ routes[p] = fn; }},
    get(p, fn) {{ routes[p] = fn; }},
    use() {{}},
  }});
  for (const ep of ['/guanlan/api/research', '/guanlan/api/swap-compare']) {{
    let code = 0;
    const resObj = {{ setHeader() {{}}, status(c) {{ code = c; return this; }}, json() {{}}, end() {{}} }};
    await routes[ep]({{ method: 'POST', headers: {{}}, query: {{}} }}, resObj);
    assert.equal(code, 405, `${{ep}} must reject POST with 405`);
  }}
  console.log('NODE_BATCH9_OK');
}})();
"""
            proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
            self.assertIn("NODE_BATCH9_OK", proc.stdout)

    @unittest.skipUnless(
        (ROOT / "market_data" / "research_history_v1.sqlite").is_file(),
        "local research SQLite archive not present",
    )
    def test_real_research_endpoint_reads_sqlite_archive(self) -> None:
        router_path = str(ROOT / "ui_routes.cjs").replace("\\", "/")
        root_str = str(ROOT).replace("\\", "/")
        script = f"""
const assert = require('node:assert/strict');
const {{ createGuanLanRouter }} = require({json.dumps(router_path)});
(async () => {{
  const router = createGuanLanRouter({{ root: {json.dumps(root_str)}, callTool: async () => ({{ status: 'success', result: {{}} }}) }});
  const d = await router.handlers.handleResearch();
  assert.equal(d.archive.sqlite.exists, true);
  assert.ok(d.archive.sqlite.size_mb > 500, 'expected real SQLite archive > 500 MB');
  assert.equal(d.archive.report.exists, true);
  console.log('REAL_RESEARCH_MB=' + d.archive.sqlite.size_mb);
}})();
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("REAL_RESEARCH_MB=", proc.stdout)


if __name__ == "__main__":
    unittest.main()
