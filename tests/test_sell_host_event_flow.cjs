'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const { performance } = require('node:perf_hooks');
const { createHostEventFlow } = require('../sell_host_event_flow.cjs');

const lead = { title: 'Public fixture', url: 'https://example.org/a',
    verification: 'unverified_search_lead' };
const primaryReply = { content: [{ type: 'text', text: 'Primary fixture' }] };
const backupReply = { original_plugin_output: 'Backup fixture' };
const inspectLeads = () => ({ status: 'leads', leads: [lead] });

function query(overrides = {}) {
    return { symbol: '600000', company: 'Public Fixture',
        deadline: performance.now() + 3000, primaryMs: 1000,
        backupReserveMs: 500, ...overrides };
}

test('a timed-out primary falls back to secondary and stays occupied until host settlement', async () => {
    const calls = [];
    let release;
    const manager = {
        processToolCall(provider) {
            calls.push(provider);
            if (provider === 'YouSearch' && !release) {
                return new Promise(resolve => { release = resolve; });
            }
            return provider === 'TavilySearch' ? backupReply : primaryReply;
        },
    };
    const collect = createHostEventFlow(manager, inspectLeads);
    const retry = createHostEventFlow(manager, inspectLeads);
    try {
        const first = await collect(query({ primaryMs: 60 }));
        assert.deepEqual(first.attempts, [
            { provider: 'YouSearch', status: 'timeout' },
            { provider: 'VSearch', status: 'leads' },
        ]);
        assert.equal(first.provider, 'VSearch');
        assert.equal(first.leads[0].verification, 'unverified_search_lead');
        assert.equal((await retry(query())).provider, 'VSearch');
        assert.deepEqual(calls, ['YouSearch', 'VSearch', 'VSearch']);
    } finally {
        if (release) release(primaryReply);
    }
    await new Promise(resolve => setImmediate(resolve));
    assert.equal((await collect(query())).provider, 'YouSearch');
});

test('explicitly no relevant leads does not call the backup', async () => {
    const calls = [];
    const collect = createHostEventFlow({
        processToolCall(provider) {
            calls.push(provider);
            return primaryReply;
        },
    }, () => ({ status: 'no_relevant_leads' }));
    const result = await collect(query());
    assert.equal(result.status, 'no_relevant_leads');
    assert.equal(result.scope, 'no_relevant_leads_in_this_search_only');
    assert.deepEqual(calls, ['YouSearch']);
});

test('rejected evidence across primary and secondary falls through to backup failure', async () => {
    const calls = [];
    const collect = createHostEventFlow({
        processToolCall(provider) {
            calls.push(provider);
            return provider === 'TavilySearch' ? { status: 'error' } : primaryReply;
        },
    }, () => ({ status: 'leads', leads: [{ ...lead, verification: 'verified' }] }));
    const result = await collect(query());
    assert.equal(result.status, 'unverified');
    assert.equal(result.leads, undefined);
    assert.deepEqual(calls, ['YouSearch', 'VSearch', 'TavilySearch']);
    assert.deepEqual(result.attempts.map(attempt => attempt.status),
        ['unverified_leads', 'unverified_leads', 'error']);
});

test('three-tier search payloads prioritize breaking industry catalysts across YouSearch, VSearch and TavilySearch', async () => {
    const captured = [];
    const collect = createHostEventFlow({
        processToolCall(provider, args) {
            captured.push({ provider, args });
            return provider === 'TavilySearch' ? backupReply : { status: 'error' };
        },
    }, inspectLeads);
    const result = await collect(query({ company: '生益科技' }));
    assert.equal(result.status, 'leads');
    assert.equal(result.provider, 'TavilySearch');
    assert.equal(captured.length, 3);
    const youTopic = captured[0].args.SearchTopic;
    assert.ok(youTopic.includes('突发时事与产业链催化'));
    assert.ok(youTopic.indexOf('行业与产业链突发热点') < youTopic.indexOf('公司及交易所公告'));
    const vsearchArgs = captured[1].args;
    assert.equal(captured[1].provider, 'VSearch');
    assert.equal(vsearchArgs.ShowURL, true);
    assert.ok(vsearchArgs.Keywords.includes('行业热点'));
    const tavilyArgs = captured[2].args;
    assert.equal(tavilyArgs.topic, 'news');
    assert.equal(tavilyArgs.time_range, 'month');
    assert.equal(tavilyArgs.search_depth, 'advanced');
    assert.equal(tavilyArgs.max_results, 8);
    assert.ok(tavilyArgs.query.includes('行业热点'));
    assert.ok(!tavilyArgs.query.includes('|'));
});