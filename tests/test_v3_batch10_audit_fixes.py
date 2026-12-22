# -*- coding: utf-8 -*-
"""Batch 10 verification: external audit fixes (6088 sizing route, CORS, auth mount, stdio, logs, JSON, configs)."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestV3Batch10AuditFixes(unittest.TestCase):
    def test_local_http_sizing_route_and_cors_hardening(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            router_path = str(ROOT / "ui_routes.cjs").replace("\\", "/")
            script = f"""
const assert = require('node:assert/strict');
const http = require('node:http');
const {{ startLocalUiServer }} = require({json.dumps(router_path)});

function httpGet(port, path, headers = {{}}) {{
  return new Promise((resolve, reject) => {{
    const req = http.request({{ host: '127.0.0.1', port, path, method: 'GET', headers }}, res => {{
      let body = '';
      res.on('data', c => body += c);
      res.on('end', () => resolve({{ status: res.statusCode, headers: res.headers, body }}));
    }});
    req.on('error', reject);
    req.end();
  }});
}}

(async () => {{
  const calls = [];
  const srv = startLocalUiServer({{
    root: {json.dumps(tmp)},
    port: 0,
    host: '127.0.0.1',
    callTool: async (args) => {{
      calls.push(args.command);
      if (args.command === 'position_size') {{
        return {{ status: 'success', result: {{ symbol: args.symbol, shares_final: 100 }} }};
      }}
      return {{ status: 'success', result: {{}} }};
    }}
  }});
  await new Promise(r => srv.server.once('listening', r));
  const port = srv.server.address().port;
  try {{
    // 1. /sizing MUST hit position_size handler, NOT :symbol drawer handler
    const sz = await httpGet(port, '/guanlan/api/stock/600036/sizing?entry=40&tiers=20000,100000');
    assert.equal(sz.status, 200, '6088 /sizing must return 200, got ' + sz.body);
    const szJson = JSON.parse(sz.body);
    assert.equal(szJson.symbol, '600036');
    assert.equal(szJson.sizing.shares_final, 100);
    assert.ok(calls.includes('position_size'), 'must invoke position_size');

    // 2. CORS must reject null and file:// origins
    for (const badOrigin of ['null', 'file://', 'https://evil.example']) {{
      const resp = await httpGet(port, '/guanlan/api/stock/600036/sizing', {{ Origin: badOrigin }});
      assert.equal(resp.headers['access-control-allow-origin'], undefined, 'must reject origin=' + badOrigin);
    }}

    // 3. CORS must still allow loopback http origin
    const okOrigin = await httpGet(port, '/guanlan/api/stock/600036/sizing', {{ Origin: 'http://127.0.0.1:6088' }});
    assert.equal(okOrigin.headers['access-control-allow-origin'], 'http://127.0.0.1:6088');

    console.log('HTTP_BATCH10_OK');
  }} finally {{
    srv.close();
  }}
}})();
"""
            proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
            self.assertIn("HTTP_BATCH10_OK", proc.stdout)

    def test_register_routes_only_mounts_admin_router(self) -> None:
        entry_path = str(ROOT / "sell_host_entry.cjs").replace("\\", "/")
        script = f"""
const assert = require('node:assert/strict');
const entry = require({json.dumps(entry_path)});
assert.equal(entry.registerRoutes.length, 4, 'Plugin.js requires registerRoutes.length >= 4');
const appCalls = [];
const adminCalls = [];
const makeMock = (arr) => ({{
  all(p) {{ arr.push(['all', p]); }},
  get(p) {{ arr.push(['get', p]); }},
  use(p) {{ arr.push(['use', p]); }},
}});
entry.registerRoutes(makeMock(appCalls), makeMock(adminCalls), {{}}, '');
assert.equal(appCalls.length, 0, 'must NOT mount on unauthenticated top-level app');
assert.ok(adminCalls.length > 0, 'must mount on adminApiRouter');
console.log('MOUNT_GUARD_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("MOUNT_GUARD_OK", proc.stdout)

    def test_research_loads_json_and_handles_missing_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            router_path = str(ROOT / "ui_routes.cjs").replace("\\", "/")
            real_root = str(ROOT).replace("\\", "/")
            script = f"""
const assert = require('node:assert/strict');
const {{ createGuanLanRouter }} = require({json.dumps(router_path)});
(async () => {{
  const realRouter = createGuanLanRouter({{ root: {json.dumps(real_root)}, callTool: async () => ({{}}) }});
  const ok = await realRouter.handlers.handleResearch();
  assert.equal(ok.status, 'ok');
  assert.equal(ok.summary_file, 'docs/ablation_summary_v1.json');
  assert.equal(ok.constitution.length, 5);
  assert.equal(ok.ablation.c5_rsi_oos.length, 5);

  const emptyRouter = createGuanLanRouter({{ root: {json.dumps(tmp)}, callTool: async () => ({{}}) }});
  const missing = await emptyRouter.handlers.handleResearch();
  assert.equal(missing.status, 'unavailable');
  assert.equal(missing.reason, 'ablation_summary_missing');
  console.log('RESEARCH_JSON_OK');
}})();
"""
            proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
            self.assertIn("RESEARCH_JSON_OK", proc.stdout)

    def test_main_py_stdio_normalization_and_funnel_log_path(self) -> None:
        main_py = ROOT / "main.py"
        # Empty stdin must include status=error and non-empty error
        p_empty = subprocess.run(
            [sys.executable, str(main_py)],
            input="",
            text=True,
            capture_output=True,
            cwd=str(ROOT),
            check=False,
        )
        empty_out = json.loads(p_empty.stdout.strip().splitlines()[-1])
        self.assertEqual(empty_out.get("status"), "error")
        self.assertTrue(empty_out.get("error"))

        # Invalid params string must go through _emit_stdio_output and include error
        p_bad = subprocess.run(
            [sys.executable, str(main_py)],
            input=json.dumps({"command": "self_check", "params": "not_valid_kv"}),
            text=True,
            capture_output=True,
            cwd=str(ROOT),
            check=False,
        )
        bad_out = json.loads(p_bad.stdout.strip().splitlines()[-1])
        self.assertEqual(bad_out.get("status"), "error")
        self.assertTrue(bad_out.get("error"))

        src = main_py.read_text(encoding="utf-8")
        logs_idx = src.find('os.path.join(PLUGIN_DIR, "logs", f"funnel_{_date}.log")')
        root_idx = src.find('os.path.join(PLUGIN_DIR, f"funnel_{_date}.log")')
        self.assertGreater(logs_idx, 0, "must look in logs/ for cached funnel log")
        self.assertGreater(root_idx, logs_idx, "logs/ must be checked before legacy root path")
        self.assertNotIn('print(json.dumps({"error": "无输入"}', src)
        self.assertIn('_emit_stdio_output({\n                            "status": "error",\n                            "error_code": "obsolete_financial_pool"', src)

    def test_gitignore_manifest_and_env_example_synced(self) -> None:
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for item in [
            "decision_receipts.json",
            "decision_snapshots/",
            "blind_eval_ledger.jsonl",
            "blind_eval_protocol_v1.json",
        ]:
            self.assertIn(item, gitignore)

        manifest = json.loads((ROOT / "plugin-manifest.json").read_text(encoding="utf-8"))
        schema = manifest.get("configSchema") or {}
        self.assertIn("GUANLAN_UI_ENABLED", schema)
        self.assertIn("GUANLAN_UI_PORT", schema)

        env_ex = (ROOT / "config.env.example").read_text(encoding="utf-8")
        self.assertIn("GUANLAN_UI_ENABLED", env_ex)
        self.assertIn("GUANLAN_UI_PORT", env_ex)


if __name__ == "__main__":
    unittest.main()
