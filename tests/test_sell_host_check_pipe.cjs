'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { performance } = require('node:perf_hooks');
const { createCheckPipe } = require('../sell_host_check_pipe.cjs');
const { createHostEventFlow } = require('../sell_host_event_flow.cjs');
const { createEvidenceInspector } = require('../sell_host_evidence_inspector.cjs');
const { createHostCommand } = require('../sell_host_command.cjs');

const source = path.resolve(__dirname, '..');
const symbol = '600000';
const original = {
    symbol, name: 'Public Fixture', status: 'active', shares: 100,
    position_id: 'pos.real.first', cost: 10.5,
};
const sources = [
    'sell_host_check_worker.py', 'sell_check_service.py', 'sell_checker.py',
    'sell_market_evidence.py', 'sell_execution_evidence.py',
    'sell_event_cache.py', 'sell_event_evidence.py',
    'sell_event_search.py', 'real_ledger.py', 'ledger_batch.py',
    'ledger_recovery.py', 'ledger_io.py', 'sell_host_evidence_worker.py',
];

function fixture(t) {
    const python = process.env.GUANLAN_FIXTURE_PYTHON;
    assert.ok(python && path.isAbsolute(python), 'absolute fixture Python path required');
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-sell-pipe-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    for (const name of sources) {
        fs.copyFileSync(path.join(source, name), path.join(root, name));
    }

    const put = (name, body) => fs.writeFileSync(path.join(root, name), body, 'utf8');
    const writePosition = position => put('positions.json', JSON.stringify({ positions: [position] }));
    writePosition(original);
    put('trades.json', '[]');
    put('real_exit_plans.jsonl', JSON.stringify({
        domain: 'real', position_id: original.position_id, state: 'confirmed',
        version: 1, confirmed_at: '2026-01-01T09:30:00+08:00',
        effective_at: '2026-01-01T09:30:00+08:00', hard_stop: 10, confirmation: 'intraday',
    }) + '\n');
    put('real_exit_triggers.jsonl', JSON.stringify({
        domain: 'real', position_id: original.position_id, plan_version: 1,
        observed_at: '2026-01-02T10:05:00+08:00', kind: 'intraday', price: 9.9,
    }) + '\n');

    put('main.py', [
        'from filelock import FileLock',
        'from pathlib import Path',
        'DATA_LOCK = FileLock(str(Path(__file__).with_name("fixture.lock")))',
        'def _calc_fees(*args):',
        '    return {"total_fee": 5}',
    ].join('\n'));
    put('sell_market_worker.py', [
        'def fetch_market(symbol, snapshot, *, deadline):',
        '    return {"status": "unavailable", "reason": "offline_fixture"}',
    ].join('\n'));

    const environment = Object.fromEntries(
        ['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR']
            .filter(key => process.env[key])
            .map(key => [key, process.env[key]]),
    );
    return {
        root, writePosition,
        command(options = {}) {
            return createHostCommand({ root, python, environment, ...options });
        },
        run(collect, fast = false) {
            const check = createCheckPipe({ root, python, environment, collect });
            return check({ symbol, domain: 'real', fast, forceRefresh: false },
                { deadline: performance.now() + 14000 });
        },
    };
}

test('confirm an exit plan through the command and read it back in one sell check', async t => {
    const f = fixture(t);
    for (const name of ['main.py', 'gl_config.py', 'gl_catalyst_review.py', 'sell_exit_plan.py']) {
        fs.copyFileSync(path.join(source, name), path.join(f.root, name));
    }
    fs.unlinkSync(path.join(f.root, 'real_exit_plans.jsonl'));
    fs.unlinkSync(path.join(f.root, 'real_exit_triggers.jsonl'));

    const positions = fs.readFileSync(path.join(f.root, 'positions.json'));
    const trades = fs.readFileSync(path.join(f.root, 'trades.json'));
    const calls = [];
    const command = f.command({
        checkEnabled: true,
        searchEnabled: true,
        environment: {
            ...Object.fromEntries(['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'PATH']
                .filter(key => process.env[key]).map(key => [key, process.env[key]])),
            GUANLAN_SELL_PLAN_ENABLED: '1',
        },
        pluginManager: {
            async processToolCall(provider) {
                calls.push(provider);
                return { content: [{ type: 'text', text:
                    '### 参考来源\n1. [Public fixture](<https://example.org/notice>)\n' }] };
            },
        },
    });
    const saved = await command({
        command: 'sell_plan_confirm', symbol,
        params: {
            confirm: true, domain: 'real', position_id: original.position_id,
            expected_version: 0, thesis: 'Fixture thesis', invalidation: 'Fixture invalidation',
            hard_stop: 9.5, confirmation: 'close',
        },
    });
    assert.equal(saved.status, 'confirmed', JSON.stringify(saved));
    assert.equal(saved.plan.version, 1);
    assert.deepEqual(calls, []);

    const checked = await command({ command: 'sell_check', symbol });
    assert.equal(checked.status, 'ok', JSON.stringify(checked));
    assert.equal(checked.exit_plan.plan.version, 1);
    assert.equal(checked.strategy_signal.trigger_price, 9.5);
    assert.equal(checked.strategy_signal.hard_trigger_confirmed, false);
    assert.equal(checked.events.status, 'leads');
    assert.equal(checked.events.leads[0].verification, 'unverified_search_lead');
    assert.deepEqual(calls, ['YouSearch']);
    assert.deepEqual(fs.readFileSync(path.join(f.root, 'positions.json')), positions);
    assert.deepEqual(fs.readFileSync(path.join(f.root, 'trades.json')), trades);
    assert.equal(fs.existsSync(path.join(f.root, 'account.json')), false);
});

test('host pipe preserves a confirmed price signal after both providers fail', async t => {
    const f = fixture(t);
    const calls = [];
    const collect = createHostEventFlow({
        processToolCall(provider) {
            calls.push(provider);
            return { status: 'error' };
        },
    }, () => assert.fail('an error reply must not reach inspection'));
    const before = fs.readFileSync(path.join(f.root, 'positions.json'));
    const result = await f.run(options => collect({
        ...options, primaryMs: 1000, backupReserveMs: 500,
    }));
    assert.equal(result.status, 'ok', JSON.stringify(result));
    assert.equal(result.events.status, 'unverified');
    assert.equal(result.strategy_signal.hard_trigger_confirmed, true);
    assert.equal(result.strategy_signal.trigger_source, 'confirmed_record');
    assert.deepEqual(calls, ['YouSearch', 'VSearch', 'TavilySearch']);
    assert.deepEqual(fs.readFileSync(path.join(f.root, 'positions.json')), before);
    assert.equal(fs.existsSync(path.join(f.root, 'account.json')), false);
});

test('host pipe returns parsed leads without upgrading their verification', async t => {
    const f = fixture(t);
    const calls = [];
    const inspect = createEvidenceInspector({
        root: f.root, python: process.env.GUANLAN_FIXTURE_PYTHON,
    });
    const collect = createHostEventFlow({
        processToolCall(provider) {
            calls.push(provider);
            return {
                content: [{ type: 'text', text: [
                    'Narrative text is not a source.',
                    '### \u53c2\u8003\u6765\u6e90',
                    '1. [Public fixture](<https://example.org/disclosure>)',
                    '',
                    '   > Fixture excerpt.',
                ].join('\n') }],
            };
        },
    }, inspect);
    const result = await f.run(options => collect({
        ...options, primaryMs: 4000, backupReserveMs: 500,
    }));
    assert.equal(result.status, 'ok', JSON.stringify(result));
    assert.deepEqual(calls, ['YouSearch']);
    assert.equal(result.events.status, 'leads', JSON.stringify(result.events));
    assert.equal(result.events.leads.length, 1);
    assert.equal(result.events.leads[0].url, 'https://example.org/disclosure');
    assert.equal(result.events.leads[0].verification, 'unverified_search_lead');
    assert.equal(result.events.leads[0].published_at, null);
    assert.equal(result.strategy_signal.hard_trigger_confirmed, true);
    assert.equal(result.strategy_signal.trigger_source, 'confirmed_record');
});

test('candidate command is disabled by default and does not start search', async t => {
    const f = fixture(t);
    const command = f.command({
        pluginManager: { processToolCall() { assert.fail('search should not start'); } },
    });
    assert.deepEqual(await command({ command: 'sell_check', symbol }), {
        status: 'unavailable', reason: 'sell_check_not_enabled',
    });
});

test('candidate command caches only event leads and does not fall back to cache on forced failure', async t => {
    const f = fixture(t);
    const calls = [];
    let failed = false;
    const command = f.command({
        checkEnabled: true,
        searchEnabled: true,
        pluginManager: {
            processToolCall(provider) {
                calls.push(provider);
                if (failed) return { status: 'error' };
                return { content: [{ type: 'text', text: [
                    '### \u53c2\u8003\u6765\u6e90',
                    '1. [Public fixture](<https://example.org/disclosure>)',
                ].join('\n') }] };
            },
        },
    });
    const args = { command: 'sell_check', symbol };
    const first = await command(args);
    assert.equal(first.status, 'ok', JSON.stringify(first));
    assert.equal(first.events.status, 'leads', JSON.stringify(first.events));
    assert.equal(first.events.cache, 'miss');
    assert.ok(first.events.fetched_at_epoch > 0);
    assert.equal(first.strategy_signal.hard_trigger_confirmed, true);

    const cached = await command(args);
    assert.equal(cached.status, 'ok', JSON.stringify(cached));
    assert.equal(cached.events.cache, 'hit');
    assert.equal(cached.events.fetched_at_epoch, first.events.fetched_at_epoch);
    assert.ok(Number.isInteger(cached.events.cache_age_seconds));
    assert.equal(cached.events.leads[0].verification, 'unverified_search_lead');
    assert.deepEqual(calls, ['YouSearch']);

    failed = true;
    const refreshed = await command({ ...args, params: '{"force_refresh":true}' });
    assert.equal(refreshed.status, 'ok', JSON.stringify(refreshed));
    assert.equal(refreshed.events.status, 'unverified');
    assert.equal(refreshed.events.leads, undefined);
    assert.equal(refreshed.strategy_signal.hard_trigger_confirmed, true);
    assert.deepEqual(calls, ['YouSearch', 'YouSearch', 'VSearch', 'TavilySearch']);
});

test('fast pipe never invokes host search', async t => {
    const f = fixture(t);
    let calls = 0;
    const result = await f.run(() => {
        calls++;
        return { status: 'unverified' };
    }, true);
    assert.equal(result.status, 'ok', JSON.stringify(result));
    assert.equal(result.events.reason, 'fast_no_event_search');
    assert.equal(result.strategy_signal.hard_trigger_confirmed, true);
    assert.equal(calls, 0);
});

test('host pipe discards the old conclusion when the position changes during search', async t => {
    const f = fixture(t);
    const result = await f.run(({ symbol: requestedSymbol, company }) => {
        assert.equal(requestedSymbol, symbol);
        assert.equal(company, original.name);
        f.writePosition({ ...original, position_id: 'pos.real.reopened' });
        return { status: 'unverified' };
    });
    assert.equal(result.status, 'blocked', JSON.stringify(result));
    assert.equal(result.reason, 'position_or_plan_changed');
    assert.equal(result.strategy_signal, undefined);
    assert.equal(result.execution, undefined);
});