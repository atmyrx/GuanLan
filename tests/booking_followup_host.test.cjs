'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { createFollowupEvidence } = require('../booking_followup_evidence.cjs');
const { createFollowupRunner } = require('../booking_followup_runner.cjs');

const intent = {
    domain: 'real', event_id: 'daily.real.fixture',
    position_id: 'pos.real.fixture', work_kind: 'daily_position_review',
};
const basis = {
    event: { ...intent, symbol: '600000', trade_date: '2026-12-04' },
    position: { position_id: intent.position_id, status: 'active' },
    exit_plan: { status: 'ok', plan: { version: 2 } },
};
const result = {
    status: 'ok', symbol: '600000', domain: 'real',
    strategy_signal: { position_id: intent.position_id },
    exit_plan: basis.exit_plan,
    closing_evidence: {
        status: 'ok',
        quote: { kind: 'official_close', trade_date: '2026-12-04', price: 10.25 },
    },
};

test('daily review requests official close and rejects missing or other-day evidence', async () => {
    for (const closing_evidence of [
        undefined,
        { status: 'ok', quote: { ...result.closing_evidence.quote, trade_date: '2026-12-07' } },
        { status: 'ok', quote: { ...result.closing_evidence.quote, kind: 'live' } },
    ]) {
        const evaluate = createFollowupEvidence({
            checkEnabled: true,
            check: async options => {
                assert.equal(options.requireClose, true);
                assert.equal(options.fast, false);
                return { ...result, closing_evidence };
            },
        });
        assert.deepEqual(await evaluate(intent, basis), {
            outcome: 'needs_review', reason: 'target_day_official_close_unverified',
        });
    }
});

test('runner writes evidence_ready, not a finished assessment or approved plan', async () => {
    const requests = [];
    const runner = createFollowupRunner({
        evaluate: createFollowupEvidence({ checkEnabled: true, check: async () => result }),
        worker: async request => {
            requests.push(request);
            if (request.op === 'discover') return { status: 'ok', items: [intent] };
            if (request.op === 'claim') {
                return { status: 'leased', state: { lease_token: 'a'.repeat(32) }, basis };
            }
            return { status: request.outcome };
        },
    });
    const drained = await runner.drain();
    assert.equal(drained.status, 'ok');
    assert.deepEqual(requests.map(request => request.op), ['discover', 'claim', 'finish']);
    assert.equal(requests[2].outcome, 'evidence_ready');
    assert.equal(requests[2].evidence.sell_check.closing_evidence.quote.trade_date, '2026-12-04');
    assert.equal(drained.results[0].status, 'evidence_ready');
});

test('stopping in-flight evidence collection leaves the lease without a finish write', async () => {
    const requests = [];
    let runner;
    runner = createFollowupRunner({
        worker: async request => {
            requests.push(request.op);
            if (request.op === 'discover') return { status: 'ok', items: [intent] };
            return { status: 'leased', state: { lease_token: 'b'.repeat(32) }, basis };
        },
        evaluate: async (_, __, { signal }) => {
            runner.stop();
            assert.equal(signal.aborted, true);
            return { outcome: 'evidence_ready', evidence: { fixture: true } };
        },
    });
    assert.equal((await runner.drain()).status, 'stopped');
    assert.deepEqual(requests, ['discover', 'claim']);
});

test('scheduled command round trip crosses the real Node to Python boundary', async t => {
    const fs = require('node:fs');
    const os = require('node:os');
    const path = require('node:path');
    const { createHostCommand } = require('../sell_host_command.cjs');
    const { createBookingFollowupWorker } = require('../sell_host_python_worker.cjs');
    const python = process.env.GUANLAN_FIXTURE_PYTHON;
    assert.ok(python && path.isAbsolute(python), 'absolute fixture Python path required');
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-followup-host-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    const source = path.resolve(__dirname, '..');
    for (const name of [
        'main.py', 'gl_config.py', 'plugin-manifest.json', 'paper_trading.py',
        'real_ledger.py', 'ledger_batch.py', 'ledger_recovery.py', 'ledger_io.py',
        'booking_followup_worker.py', 'booking_followup_store.py', 'booking_followup_state.py',
        'sell_checker.py', 'sell_market_evidence.py',
    ]) {
        fs.copyFileSync(path.join(source, name), path.join(root, name));
    }
    const put = (name, data) => fs.writeFileSync(path.join(root, name), JSON.stringify(data) + '\n');
    const symbol = '600000';
    const sale = {
        domain: 'real', position_id: 'pos.real.fixture',
        event_id: 'evt.real.fixture-sale', work_kind: 'sale_evaluation',
    };
    const execution = {
        symbol, position_id: sale.position_id, event_id: sale.event_id,
        action: 'sell', shares: 100, price: 11, date: '2026-12-04',
    };
    put('positions.json', { positions: [{
        symbol, position_id: sale.position_id, status: 'closed', shares: 0, cost: 10,
    }] });
    put('trades.json', [execution]);
    put('account.json', { available_cash: 1000, total_capital: 1000 });
    put('real_lifecycle.jsonl', {
        symbol, domain: sale.domain, event_id: sale.event_id, position_id: sale.position_id,
        followup_intents: [sale.work_kind],
    });
    const runtime = Object.fromEntries(
        ['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'PATH']
            .filter(key => typeof process.env[key] === 'string')
            .map(key => [key, process.env[key]]),
    );
    const worker = createBookingFollowupWorker({ root, python, environment: runtime });
    const claimed = await worker({ op: 'claim', intent: sale });
    assert.equal(claimed.status, 'leased', JSON.stringify(claimed));
    const collector = createFollowupEvidence({ check: async () => assert.fail('no market access') });
    const prepared = await collector(sale, claimed.basis);
    assert.equal(prepared.outcome, 'evidence_ready');
    const stored = await worker({
        op: 'finish', intent: sale, lease_token: claimed.state.lease_token, ...prepared,
    });
    assert.equal(stored.status, 'evidence_ready', JSON.stringify(stored));
    const dispatch = createHostCommand({
        root, python, checkEnabled: false, followupEnabled: false,
        environment: { ...runtime, GUANLAN_BOOKING_FOLLOWUP_ENABLED: '1' },
    });
    t.after(() => dispatch.stop());
    const call = (command, params) => dispatch({ command, params: JSON.stringify(params) });
    const listed = await call('booking_followup_review_list', { statuses: ['evidence_ready'] });
    assert.equal(listed.status, 'ok', JSON.stringify(listed));
    assert.deepEqual(listed.items.map(row => row.intent), [sale]);
    const read = await call('booking_followup_review_read', sale);
    assert.equal(read.status, 'evidence_ready', JSON.stringify(read));
    assert.equal(read.evidence.execution.event_id, sale.event_id);
    assert.equal(read.evidence.plan_at_execution.status, 'unknown');
    const decision = { verdict: 'evaluated', plan_adherence: 'unknown',
        rationale: 'Fixture execution only', lesson: 'Do not invent the original plan' };
    const review = { ...sale, basis_digest: read.basis_digest, decision };
    const written = await call('booking_followup_review_submit', review);
    assert.equal(written.status, 'recorded', JSON.stringify(written));
    assert.equal((await call('booking_followup_review_submit', review)).replayed, true);
    const saved = await call('booking_followup_review_read', sale);
    assert.equal(saved.status, 'completed');
    assert.deepEqual(saved.assessment, decision);
    assert.equal(fs.existsSync(path.join(root, 'real_exit_plans.jsonl')), false);
});