'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const {
    createDefaultExecutionBridgeRegistry,
} = require('../../../modules/pluginBridgeRegistry.js');

const stdio = {
    name: 'GuanLan', pluginType: 'synchronous',
    communication: { protocol: 'stdio' },
};
const direct = {
    name: 'GuanLan', pluginType: 'hybridservice',
    communication: { protocol: 'direct' },
};

const { unpackPythonReply } = require('../sell_host_stdio_reply.cjs');

function harness(reply) {
    const registry = createDefaultExecutionBridgeRegistry();
    const calls = [];
    const python = async (payload, ip) => {
        calls.push({ payload, ip });
        return structuredClone(reply);
    };
    const base = {
        toolName: 'GuanLan', requestIp: '127.0.0.1', sourceNode: 'fixture',
        executionOptions: {}, debugLog() {}, debugWarn() {}, filterFuzzyDiff() {},
        getTimestamp: () => 'fixture',
        executeStdio: (_name, payload, ip) => python(payload, ip),
        executeDirectWithTimeout: (_plugin, _name, service, args, context) =>
            service.processToolCall(args, context),
        getServiceModule: () => ({
            async processToolCall(args, context) {
                const payload = Object.keys(args).length ? JSON.stringify(args) : null;
                return unpackPythonReply(await python(payload, context.requestIp));
            },
        }),
    };
    return { registry, base, calls };
}

const inputs = [
    {},
    { command: 'fixture_read', symbol: '000001',
        params: '{"domain":"real","fast":false}', maid: 'fixture' },
];

for (const { label, result } of [
    { label: 'object', result: { positions: [], amount: 0 } },
    { label: 'nested business error unchanged', result: { status: 'error', message: 'fixture' } },
    { label: 'structured string', result: '{"rows":[1,2]}' },
    { label: 'plain string', result: 'fixture text' },
    { label: 'array', result: [{ type: 'text', text: 'fixture' }] },
    { label: 'null', result: null },
]) {
    test(`direct shim matches local stdio boundary: ${label}`, async () => {
        for (const args of inputs) {
            const { registry, base, calls } = harness({ status: 'success', result });
            const oldValue = await registry.execute(stdio, args, base);
            const newValue = await registry.execute(direct, args, base);
            assert.deepEqual(newValue, oldValue);
            assert.equal(calls.length, 2);
            assert.deepEqual(calls[1], calls[0]);
            assert.equal(calls[0].payload, Object.keys(args).length ? JSON.stringify(args) : null);
        }
    });
}

for (const reply of [
    { status: 'error', error: 'fixture denial', result: { retry_safe: false } },
    { status: 'error', error_code: 'fixture_error_without_error_text' },
]) {
    test(`direct shim matches local stdio error: ${reply.error || reply.error_code}`, async () => {
        const { registry, base } = harness(reply);
        const capture = async plugin => {
            let failure;
            try {
                await registry.execute(plugin, inputs[1], base);
            } catch (error) {
                failure = error;
            }
            assert.ok(failure instanceof Error);
            return JSON.parse(failure.message);
        };
        assert.deepEqual(await capture(direct), await capture(stdio));
    });
}