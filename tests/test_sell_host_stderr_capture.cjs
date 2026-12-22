'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { performance } = require('node:perf_hooks');
const { createPythonWorker } = require('../sell_host_python_worker.cjs');
const { createCheckPipe } = require('../sell_host_check_pipe.cjs');

const ENV = Object.fromEntries(
    ['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'PATH']
        .filter(k => process.env[k])
        .map(k => [k, process.env[k]]),
);

function fixturePython() {
    const py = process.env.GUANLAN_FIXTURE_PYTHON;
    assert.ok(py && path.isAbsolute(py), 'GUANLAN_FIXTURE_PYTHON absolute path required');
    return py;
}

test('python worker discards stderr on valid JSON reply without creating logs dir', async t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-stderr-ok-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    fs.writeFileSync(path.join(root, 'main.py'), [
        'import json, sys',
        'sys.stderr.write("[GuanLan] harmless warning\\n")',
        'print(json.dumps({"status": "success", "result": {"ok": True}}))',
    ].join('\n'), 'utf8');

    const run = createPythonWorker({ root, python: fixturePython(), environment: ENV, timeoutMs: 10000 });
    const res = await run({ action: 'fixture_ok' });
    assert.deepEqual(res, { ok: true });
    assert.equal(fs.existsSync(path.join(root, 'logs')), false);
});

test('python worker captures sanitized bounded stderr on crash and persists failure log', async t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-stderr-fail-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    fs.writeFileSync(path.join(root, 'main.py'), [
        'import sys',
        'sys.stderr.write("PREFIX_" + ("x" * 40000) + "\\n")',
        'sys.stderr.write("TUSHARE_TOKEN=abc123secretvalue4567890\\n")',
        'sys.stderr.write("Bearer my-super-secret-bearer-token\\n")',
        'sys.stderr.write("HEX=0123456789abcdef0123456789abcdef01234567\\n")',
        'sys.stderr.write("FINAL_CRASH_MARKER: ValueError boom\\n")',
        'sys.exit(2)',
    ].join('\n'), 'utf8');

    const run = createPythonWorker({ root, python: fixturePython(), environment: ENV, timeoutMs: 10000 });
    await assert.rejects(
        () => run({ action: 'fixture_crash' }),
        err => {
            assert.match(err.message, /invalid JSON \(exit 2\)/);
            assert.match(err.message, /FINAL_CRASH_MARKER: ValueError boom/);
            assert.ok(!err.message.includes('abc123secretvalue4567890'));
            assert.ok(!err.message.includes('my-super-secret-bearer-token'));
            return true;
        },
    );

    const logPath = path.join(root, 'logs', 'python_worker_stderr.log');
    assert.equal(fs.existsSync(logPath), true);
    const saved = fs.readFileSync(logPath, 'utf8');
    assert.match(saved, /\[stderr truncated to last 16384B\]/);
    assert.match(saved, /FINAL_CRASH_MARKER: ValueError boom/);
    assert.match(saved, /TUSHARE_TOKEN=\[REDACTED\]/);
    assert.match(saved, /Bearer \[REDACTED\]/);
    assert.match(saved, /HEX=\[REDACTED_HEX\]/);
    assert.ok(!saved.includes('abc123secretvalue4567890'));
    assert.ok(!saved.includes('PREFIX_'));
});

test('check pipe preserves unavailable contract and logs sanitized stderr on worker crash', async t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-pipe-stderr-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    fs.writeFileSync(path.join(root, 'sell_host_check_worker.py'), [
        'import sys',
        'sys.stderr.write("token=topsecret9999\\nPIPE_CRASH_MARKER\\n")',
        'sys.exit(1)',
    ].join('\n'), 'utf8');

    const check = createCheckPipe({
        root, python: fixturePython(), environment: ENV,
        collect: async () => ({ status: 'unverified' }),
    });
    const out = await check(
        { symbol: '600000', domain: 'real', fast: true, forceRefresh: false },
        { deadline: performance.now() + 10000 },
    );
    assert.deepEqual(out, { status: 'unavailable', reason: 'check_worker_no_final_reply' });

    const logPath = path.join(root, 'logs', 'check_pipe_stderr.log');
    assert.equal(fs.existsSync(logPath), true);
    const saved = fs.readFileSync(logPath, 'utf8');
    assert.match(saved, /PIPE_CRASH_MARKER/);
    assert.match(saved, /token=\[REDACTED\]/);
    assert.ok(!saved.includes('topsecret9999'));
});
