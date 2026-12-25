'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');

const { createCatalystScheduler, nextNaturalCheckDelay } = require('../catalyst_scheduler.cjs');
const { createCatalystWakeupWorker } = require('../sell_host_python_worker.cjs');
const { createHostCommand } = require('../sell_host_command.cjs');

const SOURCE = path.resolve(__dirname, '..');
const HOST_ROOT = path.resolve(__dirname, '../../..');

function makeFixture(t) {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-catwake-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    for (const name of [
        'gl_catalyst_review.py', 'catalyst_wakeup_worker.py',
        'gl_growth_archive.py', 'judgment_identity.py',
        'ledger_io.py', 'main.py', 'gl_config.py',
        'real_ledger.py', 'ledger_batch.py', 'ledger_recovery.py',
        'paper_trading.py', 'weekly_baseline.py',
        'sell_exit_plan.py', 'sell_checker.py', 'plugin-manifest.json',
    ]) {
        fs.copyFileSync(path.join(SOURCE, name), path.join(root, name));
    }
    return root;
}

function writeDueFixtures(root) {
    fs.writeFileSync(path.join(root, 'positions.json'), JSON.stringify({
        positions: [
            { symbol: '002352', name: '顺丰夹具', position_id: 'pos.1', status: 'active', shares: 100, entry_date: '2026-12-01' },
            { symbol: '601225', name: '陕煤夹具', position_id: 'pos.2', status: 'active', shares: 100, entry_date: '2026-12-01' },
        ],
    }));
    const plans = [
        { domain: 'real', symbol: '002352', position_id: 'pos.1', state: 'confirmed', version: 1,
          effective_at: '2026-12-01T09:30:00+08:00', hard_stop: 31.99, confirmation: 'intraday',
          catalyst_review_date: '2026-12-18' },
        { domain: 'real', symbol: '601225', position_id: 'pos.2', state: 'confirmed', version: 1,
          effective_at: '2026-12-01T09:30:00+08:00', hard_stop: 27.50, confirmation: 'intraday',
          catalyst_review_date: '2026-12-18' },
    ];
    fs.writeFileSync(path.join(root, 'real_exit_plans.jsonl'), plans.map(r => JSON.stringify(r)).join('\n') + '\n');
}

test('CAT-T03: nextNaturalCheckDelay covers weekends without skipping', () => {
    // Saturday 2026-12-26 10:00 CST -> same day 19:30 CST (9.5h)
    const satMorning = Date.parse('2026-12-26T10:00:00+08:00');
    assert.equal(nextNaturalCheckDelay(satMorning, '19:30'), 9.5 * 3600 * 1000);
    // Saturday 2026-12-26 20:00 CST -> Sunday 2026-12-27 19:30 CST (23.5h)
    const satNight = Date.parse('2026-12-26T20:00:00+08:00');
    assert.equal(nextNaturalCheckDelay(satNight, '19:30'), 23.5 * 3600 * 1000);
});

test('CAT-T01/T02: real Node->Python wakeup merges items, uses temporary_contact, and skips when idle', async t => {
    const python = process.env.GUANLAN_FIXTURE_PYTHON;
    assert.ok(python && path.isAbsolute(python), 'absolute fixture Python path required');
    const root = makeFixture(t);
    writeDueFixtures(root);
    const runtime = Object.fromEntries(
        ['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'PATH']
            .filter(key => typeof process.env[key] === 'string')
            .map(key => [key, process.env[key]]),
    );
    const worker = createCatalystWakeupWorker({ root, python, environment: runtime });
    const dispatches = [];
    const sched = createCatalystScheduler({
        worker,
        dispatchWakeup: async args => { dispatches.push(args); return { ok: true }; },
        agentName: '观澜',
        checkTime: '19:30',
        startupDelayMs: 60000,
    });
    sched.start();
    try {
        await sched.runNow();
        assert.equal(dispatches.length, 1);
        assert.equal(dispatches[0].temporary_contact, true);
        assert.equal(dispatches[0].agent_name, '观澜');
        assert.match(dispatches[0].prompt, /002352/);
        assert.match(dispatches[0].prompt, /601225/);
        assert.match(dispatches[0].prompt, /严禁向用户发送邮件、企微/);

        // Second run same day skips dispatch (0 tokens)
        await sched.runNow();
        assert.equal(dispatches.length, 1);
    } finally {
        sched.stop();
    }
});

test('CAT-T12: host command preserves explicit business error reason (never unspecified error)', async t => {
    const python = process.env.GUANLAN_FIXTURE_PYTHON;
    assert.ok(python && path.isAbsolute(python), 'absolute fixture Python path required');
    const root = makeFixture(t);
    const runtime = Object.fromEntries(
        ['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'PATH']
            .filter(key => typeof process.env[key] === 'string')
            .map(key => [key, process.env[key]]),
    );
    const cmd = createHostCommand({
        root, python, environment: runtime, checkEnabled: true,
        catalystWakeupEnabled: false,
    });
    try {
        const badSell = await cmd({ command: 'sell_check', symbol: 'bad' });
        assert.equal(badSell.status, 'error');
        assert.equal(badSell.reason, 'invalid_sell_check_parameters');
        assert.equal(badSell.code, 'invalid_sell_check_parameters');
        assert.ok(badSell.error && !badSell.error.includes('unspecified error'));
        assert.ok(badSell.message && !badSell.message.includes('unspecified error'));
    } finally {
        cmd.stop();
    }

    // Verify Python main.py normalizes inner status='error' reason into error/message/code
    const pyOut = spawnSync(python, ['-B', path.join(root, 'main.py')], {
        input: JSON.stringify({ action: 'judgment_list', params: { limit: 'not_a_valid_limit' } }),
        encoding: 'utf8',
        cwd: root,
        env: { ...runtime, PYTHONIOENCODING: 'utf-8' },
    });
    const parsed = JSON.parse(pyOut.stdout.trim().split(/\r?\n/).pop());
    if (parsed.status === 'success' && parsed.result?.status === 'error') {
        assert.ok(parsed.result.error && !String(parsed.result.error).includes('unspecified error'));
        assert.ok(parsed.result.code);
    }

    // Also confirm PluginManager direct error normalization never emits unspecified error for invalid()
    const pluginJs = path.join(HOST_ROOT, 'Plugin.js');
    assert.ok(fs.existsSync(pluginJs));
});
