'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const test = require('node:test');
const { unpackPythonReply } = require('../sell_host_stdio_reply.cjs');
const { createHostSearch } = require('../sell_host_search.cjs');
const { performance } = require('node:perf_hooks');
const { createPythonWorker } = require('../sell_host_python_worker.cjs');

const hostRoot = path.resolve(__dirname, '../../..');
const files = [
    'Plugin.js',
    'FileFetcherServer.js',
    'modules/captchaDecoder.js',
    'modules/toolApprovalManager.js',
    'modules/vcpLoop/toolMarkerFuzzyMatcher.js',
    'modules/foldProtocol.js',
    'modules/toolResultPrivacyGuard.js',
    'modules/toolCallRecordStore.js',
    'modules/payloadLimits.js',
    'modules/toolCallRecordInternalFilter.js',
    'modules/toolLifecycleVcpInfo.js',
    'modules/pluginBridgeRegistry.js',
    'modules/jevThirdPartyRegistry.js',
    'modules/jevClient.js',
    'modules/jevToolReview.js',
    'modules/trustRuntime.js',
    'modules/dotenvPatch.js',
    'modules/localTrustVault.js',
    'modules/protectedToolArgs.js',
    'modules/humanToolToken.js',
    'modules/pluginCallbackCredential.js',
];

async function child() {
    const manager = require(path.join(process.cwd(), 'Plugin.js'));
    const store = require(path.join(process.cwd(), 'modules/toolCallRecordStore.js'));
    console.log('FIXTURE_STAGE=host_loaded');
    let current;
    const stdio = {
        name: 'GuanLan', pluginType: 'synchronous',
        communication: { protocol: 'stdio' },
    };
    const direct = {
        name: 'GuanLan', pluginType: 'hybridservice',
        communication: { protocol: 'direct', timeout: 2000 },
    };

    // Real host result processing, synthetic Python transport. No discovery.
    const executeStdio = manager.executePlugin.bind(manager);
    manager.executePlugin = async () => structuredClone(current);
    try {
        const original = manager.plugins;
        const args = { command: 'fixture_read', symbol: '000001', maid: 'fixture' };
        const stripHostFields = value => {
            const data = { ...value };
            delete data.timestamp;
            delete data.tool_call_record_id;
            return data;
        };

        async function call(manifest) {
            original.set('GuanLan', manifest);
            manager.serviceModules.set('GuanLan', {
                manifest,
                module: {
                    processToolCall: async () => unpackPythonReply(structuredClone(current)),
                },
            });
            try {
                return { ok: stripHostFields(await manager.processToolCall(
                    'GuanLan', args, null, 'sell-fixture')) };
            } catch (error) {
                return { error: stripHostFields(JSON.parse(error.message)) };
            }
        }

        current = { status: 'success', result: { status: 'error', message: 'fixture business error' } };
        const nestedError = await call(stdio);
        assert.equal(nestedError.error?.plugin_error, 'fixture business error');
        assert.deepEqual(await call(direct), nestedError);

        current = { status: 'success', result: { status: 'rejected', reason: 'fixture_only' } };
        const rejected = await call(stdio);
        assert.equal(rejected.ok?.status, 'rejected');
        assert.deepEqual(await call(direct), rejected);

        current = { status: 'success', result: { status: 'success', result: { rows: [] } } };
        const nestedSuccess = await call(stdio);
        assert.deepEqual(nestedSuccess.ok?.rows, []);
        assert.deepEqual(await call(direct), nestedSuccess);
        manager.executePlugin = executeStdio;
        const searchDir = path.join(process.cwd(), 'synthetic-search');
        fs.mkdirSync(searchDir);
        fs.writeFileSync(path.join(searchDir, 'fixture.cjs'), [
            "const fs = require('node:fs');",
            "const args = JSON.parse(fs.readFileSync(0, 'utf8'));",
            "const configured = process.env.GUANLAN_SYNTHETIC_SEARCH_TOKEN === 'synthetic-fixture-only';",
            "const publicOnly = Object.keys(args).sort().join(',') === 'SearchTopic,research_effort';",
            "const text = JSON.stringify({ configured, publicOnly, topic: args.SearchTopic, effort: args.research_effort });",
            "process.stdout.write(JSON.stringify({ status: 'success', result: {",
            "    content: [{ type: 'text', text }]",
            "} }));",
        ].join('\n'));
        assert.equal(process.env.GUANLAN_SYNTHETIC_SEARCH_TOKEN, undefined);
        original.set('YouSearch', {
            name: 'YouSearch', pluginType: 'synchronous', basePath: searchDir,
            entryPoint: { command: 'node fixture.cjs' },
            communication: { protocol: 'stdio', timeout: 5000 },
            configSchema: { GUANLAN_SYNTHETIC_SEARCH_TOKEN: 'string' },
            pluginSpecificEnvConfig: { GUANLAN_SYNTHETIC_SEARCH_TOKEN: 'synthetic-fixture-only' },
        });
        const search = createHostSearch({
            async processToolCall(...args) {
                try {
                    return await manager.processToolCall(...args);
                } catch (error) {
                    const detail = String(error?.message || error).slice(0, 500);
                    console.error('FIXTURE_SEARCH_HOST_ERROR=' + JSON.stringify(detail));
                    throw error;
                }
            },
        });
        const searched = await search('YouSearch', {
            symbol: '600000', company: 'Public Fixture',
            deadline: performance.now() + 6000,
        });
        assert.equal(searched.status, 'ok', JSON.stringify(searched));
        assert.equal(searched.reply.status, 'success');
        assert.equal(searched.reply.result.content[0].type, 'text');
        const evidence = JSON.parse(searched.reply.result.content[0].text);
        assert.equal(evidence.configured, true);
        assert.equal(evidence.publicOnly, true);
        assert.equal(evidence.effort, 'standard');
        assert.match(evidence.topic, /600000 Public Fixture/);

        const tavilyDir = path.join(process.cwd(), 'synthetic-tavily');
        fs.mkdirSync(tavilyDir);
        fs.writeFileSync(path.join(tavilyDir, 'fixture.cjs'), [
            "const fs = require('node:fs');",
            "const args = JSON.parse(fs.readFileSync(0, 'utf8'));",
            "const configured = process.env.GUANLAN_SYNTHETIC_TAVILY_TOKEN === 'synthetic-tavily-only';",
            "const noPrimaryToken = process.env.GUANLAN_SYNTHETIC_SEARCH_TOKEN === undefined;",
            "const publicOnly = Object.keys(args).sort().join(',') === 'max_results,query,search_depth,time_range,topic';",
            "const queryValid = args.query.includes('Public Fixture 600000') && args.query.includes('行业热点');",
            "if (!configured || !noPrimaryToken || !publicOnly || !queryValid || args.topic !== 'news' || args.time_range !== 'month' || args.search_depth !== 'advanced' || args.max_results !== 8) {",
            "    process.stdout.write(JSON.stringify({ status: 'error', error: 'synthetic Tavily contract mismatch' }));",
            "} else {",
            "    process.stdout.write(JSON.stringify({ status: 'success', result: '### Search results\\n1. **[Fixture](https://example.org/a)**' }));",
            "}",
        ].join('\n'));
        original.set('TavilySearch', {
            name: 'TavilySearch', pluginType: 'synchronous', basePath: tavilyDir,
            entryPoint: { command: 'node fixture.cjs' },
            communication: { protocol: 'stdio', timeout: 5000 },
            configSchema: { GUANLAN_SYNTHETIC_TAVILY_TOKEN: 'string' },
            pluginSpecificEnvConfig: { GUANLAN_SYNTHETIC_TAVILY_TOKEN: 'synthetic-tavily-only' },
        });
        const backup = await search('TavilySearch', {
            symbol: '600000', company: 'Public Fixture',
            deadline: performance.now() + 6000,
        });
        assert.deepEqual(backup, {
            status: 'ok',
            reply: { status: 'success', result: '### Search results\n1. **[Fixture](https://example.org/a)**' },
        });
        console.log('FIXTURE_STAGE=host_search_config_verified');

        const python = process.env.GUANLAN_FIXTURE_PYTHON;
        assert.ok(python && path.isAbsolute(python), 'absolute fixture Python path required');
        const source = path.resolve(__dirname, '..');
        const workerDir = path.join(process.cwd(), 'synthetic-guanlan');
        fs.mkdirSync(workerDir);
        for (const name of [
            'main.py', 'gl_config.py', 'gl_catalyst_review.py', 'gl_paper_todo.py', 'gl_pulse_watch.py', 'gl_exit_lifecycle.py', 'gl_exit_policy.py', 'gl_exit_quality.py', 'real_ledger.py', 'ledger_batch.py',
            'ledger_recovery.py', 'ledger_io.py', 'paper_trading.py', 'weekly_baseline.py', 'plugin-manifest.json',
        ]) {
            fs.copyFileSync(path.join(source, name), path.join(workerDir, name));
        }

        const originalManifest = {
            ...stdio,
            basePath: workerDir,
            entryPoint: { command: 'python -B main.py' },
            communication: { protocol: 'stdio', timeout: 10000 },
        };
        const candidateManifest = {
            ...direct,
            communication: { protocol: 'direct', timeout: 10000 },
        };
        const runPython = createPythonWorker({
            root: workerDir, python, timeoutMs: 10000,
            environment: Object.fromEntries(
                ['SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'PATH']
                    .filter(name => process.env[name])
                    .map(name => [name, process.env[name]]),
            ),
        });

        async function actualCall(manifest, action) {
            original.set('GuanLan', manifest);
            manager.serviceModules.set('GuanLan', {
                manifest, module: { processToolCall: runPython },
            });
            try {
                return { ok: stripHostFields(await manager.processToolCall(
                    'GuanLan', { action }, null, 'sell-fixture')) };
            } catch (error) {
                return { error: stripHostFields(JSON.parse(error.message)) };
            }
        }

        const baseline = await actualCall(originalManifest, 'self_check');
        assert.equal(baseline.ok?.verdict, 'MATCH', JSON.stringify(baseline));
        assert.deepEqual(await actualCall(candidateManifest, 'self_check'), baseline);
        const unknown = await actualCall(originalManifest, 'fixture_unknown_command');
        assert.match(unknown.error?.plugin_error || '', /unknown_action/);
        assert.equal(unknown.error?.result?.error_code, 'unknown_action');
        assert.equal(unknown.error?.result?.action, 'fixture_unknown_command');
        assert.deepEqual(await actualCall(candidateManifest, 'fixture_unknown_command'), unknown);
        for (const name of ['positions.json', 'trades.json', 'account.json', 'config.env']) {
            assert.equal(fs.existsSync(path.join(workerDir, name)), false, name);
        }

        console.log('FIXTURE_STAGE=actual_python_parity_verified');

        const discoveryDir = path.join(process.cwd(), 'Plugin', 'GuanLan');
        fs.mkdirSync(discoveryDir, { recursive: true });
        fs.copyFileSync(
            path.join(source, 'sell_host_entry.cjs'),
            path.join(discoveryDir, 'entry.cjs'),
        );
        for (const name of [
            'sell_host_command.cjs', 'sell_host_python_worker.cjs',
            'sell_host_stdio_reply.cjs', 'sell_host_check_pipe.cjs',
            'sell_host_event_flow.cjs', 'sell_host_search.cjs',
            'sell_host_search_reply.cjs', 'sell_host_evidence_inspector.cjs',
            'sell_host_event_cache.cjs',
            'booking_followup_runner.cjs', 'followup_scheduler.cjs', 'catalyst_scheduler.cjs', 'pulse_engine.cjs', 'booking_followup_evidence.cjs',
            'routine_scheduler.cjs', 'studio_store.cjs', 'ui_routes.cjs',
        ]) {
            fs.copyFileSync(path.join(source, name), path.join(discoveryDir, name));
        }
        fs.writeFileSync(path.join(discoveryDir, 'plugin-manifest.json'), JSON.stringify({
            name: 'GuanLan', displayName: 'GuanLan discovery fixture',
            pluginType: 'hybridservice',
            entryPoint: { script: 'entry.cjs' },
            communication: { protocol: 'direct', timeout: 10000 },
            configSchema: {
                GUANLAN_PYTHON_EXECUTABLE: 'string',
                GUANLAN_AGENT_NAME: 'string',
            },
        }));
        fs.writeFileSync(path.join(discoveryDir, 'config.env'),
            'GUANLAN_AGENT_NAME=synthetic-discovery-marker\n'
            + 'GUANLAN_PYTHON_EXECUTABLE=' + JSON.stringify(python) + '\n');
        fs.writeFileSync(path.join(discoveryDir, 'main.py'), [
            'import json, os, sys',
            'args = json.load(sys.stdin)',
            'print(json.dumps({"status": "success", "result": {',
            '    "action": args.get("action"),',
            '    "marker_received": os.environ.get("GUANLAN_AGENT_NAME")',
            '        == "synthetic-discovery-marker"}}))',
        ].join('\n'));

        await manager.loadPlugins();
        assert.deepEqual([...manager.plugins.keys()], ['GuanLan']);
        assert.equal(manager.getPlugin('GuanLan')?.communication?.protocol, 'direct');
        assert.equal(typeof manager.getServiceModule('GuanLan')?.processToolCall, 'function');
        const discoveredReply = await manager.processToolCall(
            'GuanLan', { action: 'fixture_read' }, null, 'sell-discovery-fixture',
        );
        assert.deepEqual(stripHostFields(discoveredReply), {
            action: 'fixture_read', marker_received: true,
        });
        const disabledReply = await manager.processToolCall(
            'GuanLan', { action: 'sell_check', symbol: '600000' }, null, 'sell-discovery-fixture',
        );
        assert.deepEqual(stripHostFields(disabledReply), {
            status: 'unavailable', reason: 'sell_check_not_enabled',
        });
        console.log('FIXTURE_STAGE=manifest_discovery_verified');
        console.log('FIXTURE_STAGE=assertions_passed');
    } finally {
        try {
            await manager.shutdownAllPlugins();
        } finally {
            try {
                await manager.toolApprovalManager.shutdown();
            } finally {
                await store.shutdown();
            }
        }
        console.log('FIXTURE_STAGE=cleanup_finished');
    }
}

if (process.argv[2] === '--fixture-child') {
    child().catch(error => {
        console.error(error.stack);
        process.exitCode = 1;
    });
} else {
    test('isolated PluginManager final reply boundary', () => {
        const root = fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-host-reply-'));
        try {
            for (const name of files) {
                const target = path.join(root, name);
                fs.mkdirSync(path.dirname(target), { recursive: true });
                fs.copyFileSync(path.join(hostRoot, name), target);
            }
            fs.writeFileSync(path.join(root, 'toolApprovalConfig.json'),
                JSON.stringify({ enabled: false }));
            const env = {
                NODE_PATH: path.join(hostRoot, 'node_modules'),
                PATH: path.dirname(process.execPath),
            };
            for (const name of ['SystemRoot', 'WINDIR', 'TEMP', 'TMP']) {
                if (process.env[name]) env[name] = process.env[name];
            }
            if (process.platform === 'win32') {
                const windowsDir = process.env.SystemRoot || process.env.WINDIR;
                assert.ok(windowsDir && path.isAbsolute(windowsDir), 'Windows system root unavailable');
                const system32 = path.join(windowsDir, 'System32');
                const cmd = path.join(system32, 'cmd.exe');
                assert.ok(fs.statSync(cmd).isFile(), 'Windows command interpreter unavailable');
                env.SystemRoot = windowsDir;
                env.ComSpec = cmd;
                env.PATH = [path.dirname(process.execPath), system32].join(path.delimiter);
            }
            const python = process.env.GUANLAN_FIXTURE_PYTHON;
            assert.ok(python && path.isAbsolute(python), 'absolute fixture Python path required');
            env.GUANLAN_FIXTURE_PYTHON = python;
            env.PATH = [env.PATH, path.dirname(python)].join(path.delimiter);
            const run = spawnSync(process.execPath, [__filename, '--fixture-child'], {
                cwd: root, env, shell: false, encoding: 'utf8', timeout: 50000,
            });
            const diagnostics = [run.error?.message, run.stdout, run.stderr]
                .filter(Boolean).join('\n');
            assert.ok(!run.error, diagnostics);
            assert.equal(run.status, 0, diagnostics);
            assert.match(run.stdout, /FIXTURE_STAGE=host_search_config_verified/);
            assert.match(run.stdout, /FIXTURE_STAGE=actual_python_parity_verified/);
            assert.match(run.stdout, /FIXTURE_STAGE=assertions_passed/);
            assert.match(run.stdout, /FIXTURE_STAGE=cleanup_finished/);
        } finally {
            fs.rmSync(root, { recursive: true, force: true });
        }
    });
}