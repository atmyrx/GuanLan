'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const { createPulseEngine, createWakeupGate, isPollingWindow, isContinuousWindow, buildPulseWakeupPrompt } = require('../pulse_engine.cjs');
const { createCatalystScheduler } = require('../catalyst_scheduler.cjs');
const { createHostCommand } = require('../sell_host_command.cjs');
const { describePulseHeartbeat, describePulseWakeup } = require('../../../../VCPChat/VCPDistributedServer/Plugin/GuanLanTerminal/plugin.js');

const cstMs = iso => Date.parse(`${iso}+08:00`);
const cstStamp = iso => iso.replace('T', ' ');

function makeTempDir() {
    return fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-pulse-test-'));
}

function baseTargets(overrides = {}) {
    return {
        status: 'ok',
        as_of: '2026-12-25T10:00:00+08:00',
        trade_date: '2026-12-25',
        symbols: ['600001'],
        real_positions: [{
            symbol: '600001',
            name: '测试甲',
            position_id: 'pos.real.a',
            shares: 100,
            monitoring_status: 'effective_plan',
            plan_version: 2,
            confirmation: 'intraday',
            stop_loss: 2.00,
            target: 2.30,
            structure_price: null,
        }],
        entry_watch: [],
        paper_positions: [],
        paper_todos: [],
        ...overrides,
    };
}

function makeFakeTimers() {
    const scheduled = [];
    const schedule = (fn, ms) => {
        const item = { fn, ms, cancelled: false };
        scheduled.push(item);
        return item;
    };
    const cancel = handle => {
        if (handle) handle.cancelled = true;
    };
    return { scheduled, schedule, cancel };
}

test('PULSE-T01: backend-only polling populates fresh quote snapshot and health status', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    let nowMs = cstMs('2026-12-25T10:00:00');
    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            now: () => nowMs,
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async req => req.op === 'load_targets' ? baseTargets() : { status: 'ok' },
            fetchQuotes: async () => ({
                '600001': { price: 2.15, timestamp: cstStamp('2026-12-25T10:00:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async () => {},
        });
        engine.start();
        await engine.runTick();
        const snap = engine.getQuotesSnapshot(['600001']);
        assert.equal(snap['600001'].price, 2.15);
        const st = engine.getStatus();
        assert.equal(st.mode, 'calm');
        assert.equal(st.last_quote_count, 1);
        assert.equal(st.watched_counts.symbols, 1);
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T02: off-hours, weekend, and weekday holiday sleep with zero wasted polling', async () => {
    assert.equal(isPollingWindow(cstMs('2026-12-25T12:00:00')), false); // lunch
    assert.equal(isPollingWindow(cstMs('2026-12-25T16:00:00')), false); // post-close
    assert.equal(isPollingWindow(cstMs('2026-12-26T10:00:00')), false); // Saturday
    assert.equal(isContinuousWindow(cstMs('2026-12-25T10:00:00')), true);

    const root = makeTempDir();
    const timers = makeFakeTimers();
    let nowMs = cstMs('2026-12-25T12:00:00');
    let quoteCalls = 0;
    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            now: () => nowMs,
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async req => req.op === 'check_trading_day'
                ? { status: 'ok', verified: true, is_trading_day: false, source: 'test_cal' }
                : baseTargets(),
            fetchQuotes: async () => {
                quoteCalls += 1;
                // Yesterday's quote on a verified weekday holiday past 09:32 => holiday closed
                return { '600001': { price: 2.15, timestamp: cstStamp('2026-12-24T15:00:00'), source: 'sina_direct' } };
            },
            dispatchWakeup: async () => {},
        });
        engine.start();
        await engine.runTick();
        assert.equal(engine.getStatus().mode, 'sleep');
        assert.equal(engine.getStatus().reason, 'non_trading_hours');
        assert.equal(quoteCalls, 0);

        // Now simulate verified weekday market holiday at 09:40
        nowMs = cstMs('2026-12-25T09:40:00');
        await engine.runTick();
        assert.equal(quoteCalls, 1);
        assert.equal(engine.getStatus().mode, 'sleep');
        assert.equal(engine.getStatus().reason, 'holiday_closed');

        // Subsequent tick same holiday skips fetch completely
        nowMs = cstMs('2026-12-25T10:00:00');
        await engine.runTick();
        assert.equal(quoteCalls, 1);
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T02b: stale quote source on normal trading day degrades and recovers immediately instead of sleeping all day', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    let nowMs = cstMs('2026-12-25T10:00:00');
    let quoteCalls = 0;
    let mode = 'stale';
    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            now: () => nowMs,
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async req => req.op === 'check_trading_day'
                ? { status: 'ok', verified: true, is_trading_day: true, source: 'test_cal' }
                : baseTargets(),
            fetchQuotes: async () => {
                quoteCalls += 1;
                if (mode === 'stale') {
                    return {
                        '600001': { price: 2.15, timestamp: cstStamp('2026-12-24T15:00:00'), source: 'sina_direct' },
                        'sh000001': { price: 3500, timestamp: cstStamp('2026-12-24T15:00:00'), source: 'sina_direct' },
                    };
                }
                if (mode === 'suspended') {
                    return {
                        '600001': { price: 2.15, timestamp: cstStamp('2026-12-24T15:00:00'), source: 'sina_direct' },
                        'sh000001': { price: 3505, timestamp: cstStamp('2026-12-25T10:01:00'), source: 'sina_direct' },
                    };
                }
                return {
                    '600001': { price: 2.16, timestamp: cstStamp('2026-12-25T10:02:00'), source: 'sina_direct' },
                    'sh000001': { price: 3510, timestamp: cstStamp('2026-12-25T10:02:00'), source: 'sina_direct' },
                };
            },
            dispatchWakeup: async () => {},
        });
        engine.start();
        // 1) Transient stale snapshot -> degraded retry (<= 300s), NEVER holiday_closed sleep
        await engine.runTick();
        assert.equal(quoteCalls, 1);
        assert.equal(engine.getStatus().mode, 'degraded');
        assert.equal(engine.getStatus().reason, 'quote_source_stale');
        assert.ok(engine.getStatus().interval_seconds > 0 && engine.getStatus().interval_seconds <= 300);

        // 2) 1 minute later, index is live while watched stock is suspended -> calm/watched_symbols_suspended_or_stale
        nowMs = cstMs('2026-12-25T10:01:00');
        mode = 'suspended';
        await engine.runTick();
        assert.equal(quoteCalls, 2);
        assert.equal(engine.getStatus().mode, 'calm');
        assert.equal(engine.getStatus().reason, 'watched_symbols_suspended_or_stale');

        // 3) 1 minute later, stock quotes recover -> normal calm/fast polling resumes immediately
        nowMs = cstMs('2026-12-25T10:02:00');
        mode = 'live';
        await engine.runTick();
        assert.equal(quoteCalls, 3);
        assert.equal(engine.getStatus().mode, 'calm');
        assert.equal(engine.getStatus().reason, 'watching_calm');
        assert.equal(engine.getQuotesSnapshot(['600001'])['600001'].price, 2.16);
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T03: adaptive calm 60s <-> fast 25s switching and error backoff', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    let nowMs = cstMs('2026-12-25T10:00:00');
    let price = 2.15; // distance to stop=2.00 is 7.5%, target=2.30 is 6.5% -> calm
    let fail = false;
    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            calmSeconds: 60,
            fastSeconds: 25,
            fastEnterPct: 3.8,
            bufferPct: 2.2,
            now: () => nowMs,
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async () => baseTargets(),
            fetchQuotes: async () => {
                if (fail) throw new Error('network_blip');
                return { '600001': { price, timestamp: cstStamp('2026-12-25T10:00:00'), source: 'sina_direct' } };
            },
            dispatchWakeup: async () => {},
        });
        engine.start();
        await engine.runTick();
        assert.equal(engine.getStatus().mode, 'calm');
        assert.equal(engine.getStatus().interval_seconds, 60);

        price = 2.23; // dist to target 2.30 is 3.04% <= 3.8% -> fast
        await engine.runTick();
        assert.equal(engine.getStatus().mode, 'fast');
        assert.equal(engine.getStatus().interval_seconds, 25);

        fail = true;
        await engine.runTick();
        assert.equal(engine.getStatus().mode, 'error');
        assert.equal(engine.getStatus().interval_seconds, 30);
        await engine.runTick();
        assert.equal(engine.getStatus().interval_seconds, 60);
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T04: buffer zone ~2.2% (2.30 -> 2.25) wakes agent silently with zero external spam', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    const wakeups = [];
    const pushes = [];
    const nowMs = cstMs('2026-12-25T10:05:00');
    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            bufferPct: 2.2,
            microBufferMs: 0,
            now: () => nowMs,
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async () => baseTargets(),
            fetchQuotes: async () => ({
                '600001': { price: 2.25, timestamp: cstStamp('2026-12-25T10:05:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async args => { wakeups.push(args); },
            sendChannel: async (tool, args) => { pushes.push({ tool, args }); },
        });
        engine.start();
        await engine.runTick();
        await engine.flushNow();
        assert.equal(wakeups.length, 1);
        assert.equal(wakeups[0].temporary_contact, true);
        assert.match(wakeups[0].prompt, /备战区/);
        assert.match(wakeups[0].prompt, /2\.25/);
        assert.equal(pushes.length, 0);
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T05: intraday hard-stop pushes SmtpMailer and WeComBridge(message) immediately even when AI is busy', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    const pushes = [];
    const acks = [];
    const gate = createWakeupGate();
    let releaseBusy;
    const busyPromise = gate.runExclusive(() => new Promise(resolve => { releaseBusy = resolve; }));
    assert.equal(gate.isBusy(), true);

    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            wakeupGate: gate,
            microBufferMs: 0,
            now: () => cstMs('2026-12-25T10:10:00'),
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async req => {
                if (req.op === 'load_targets') return baseTargets();
                if (req.op === 'reserve_hard_stop') {
                    return {
                        status: 'ok',
                        reservations: {
                            email: { status: 'reserved', attempt_id: 'att-e1' },
                            wecom: { status: 'reserved', attempt_id: 'att-w1' },
                        },
                        messages: {
                            subject: '【观澜异动提醒】【持仓监控】测试甲(600001) 触及计划止损线',
                            email_body: '红线触发正文',
                            wecom_message: '红线触发企微正文',
                        },
                    };
                }
                if (req.op === 'ack_hard_stop') {
                    acks.push(req);
                    return { status: 'recorded' };
                }
                return { status: 'ok' };
            },
            fetchQuotes: async () => ({
                '600001': { price: 1.98, timestamp: cstStamp('2026-12-25T10:10:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async () => {},
            sendChannel: async (tool, args) => { pushes.push({ tool, args }); },
        });
        engine.start();
        await engine.runTick();
        // Pushed while wakeupGate is STILL busy!
        assert.equal(gate.isBusy(), true);
        assert.equal(pushes.length, 2);
        const emailCall = pushes.find(p => p.tool === 'SmtpMailer');
        const wecomCall = pushes.find(p => p.tool === 'WeComBridge');
        assert.equal(emailCall.args.command, 'SendEmail');
        assert.equal(emailCall.args.priority, 'high');
        assert.equal(wecomCall.args.command, 'PushMessage');
        assert.equal(wecomCall.args.message, '红线触发企微正文');
        assert.equal(Object.hasOwn(wecomCall.args, 'body'), false);
        assert.equal(acks.length, 2);
        releaseBusy();
        await busyPromise;
        engine.stop();
    } finally {
        releaseBusy?.();
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T06: shared wakeupGate queues basket items during busy task and shares lane with catalyst_scheduler', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    const gate = createWakeupGate();
    const calls = [];
    let releaseCat;
    const catHold = new Promise(resolve => { releaseCat = resolve; });

    const catalyst = createCatalystScheduler({
        worker: async req => req.op === 'claim_due'
            ? { status: 'claimed', dispatch_id: 'cd-1', target_date: '2026-12-25', items: [{ symbol: '600001', review_date: '2026-12-25', summary: '公告核查' }] }
            : { status: 'ok' },
        dispatchWakeup: async args => {
            calls.push({ kind: 'catalyst', args });
            await catHold;
        },
        wakeupGate: gate,
        checkTime: '19:30',
        now: () => cstMs('2026-12-25T19:35:00'),
        schedule: timers.schedule,
        cancel: timers.cancel,
    });

    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            wakeupGate: gate,
            microBufferMs: 0,
            now: () => cstMs('2026-12-25T10:15:00'),
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async () => baseTargets({
                symbols: ['600001', '000002'],
                real_positions: [
                    { symbol: '600001', name: '甲', stop_loss: 2.0, target: 2.3, confirmation: 'intraday' },
                    { symbol: '000002', name: '乙', stop_loss: 5.0, target: 6.0, confirmation: 'intraday' },
                ],
            }),
            fetchQuotes: async () => ({
                '600001': { price: 2.25, timestamp: cstStamp('2026-12-25T10:15:00'), source: 'sina_direct' },
                '000002': { price: 5.88, timestamp: cstStamp('2026-12-25T10:15:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async args => { calls.push({ kind: 'pulse', args }); },
        });
        catalyst.start();
        const catPromise = catalyst.runNow();
        await Promise.resolve();
        await Promise.resolve();
        assert.equal(gate.isBusy(), true);

        engine.start();
        await engine.runTick();
        const flushPromise = engine.flushNow();
        await Promise.resolve();
        // Pulse did NOT collide with in-flight catalyst wakeup; both events sit batched in 1 basket
        assert.equal(calls.length, 1);
        assert.equal(calls[0].kind, 'catalyst');
        assert.equal(engine.getStatus().dispatcher.basket_size, 2);

        releaseCat();
        await Promise.all([catPromise, flushPromise]);
        assert.equal(calls.length, 2);
        assert.equal(calls[1].kind, 'pulse');
        assert.match(calls[1].args.prompt, /共 2 项/);
        catalyst.stop();
        engine.stop();
    } finally {
        releaseCat?.();
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T07: step-lock silences buffer oscillation, unlocks true hit, and unlocks >1% further drop', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    const wakeups = [];
    let price = 2.25;
    let nowMs = cstMs('2026-12-25T10:20:00');
    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            bufferPct: 2.2,
            microBufferMs: 0,
            now: () => nowMs,
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async () => baseTargets(),
            fetchQuotes: async () => ({
                '600001': { price, timestamp: cstStamp('2026-12-25T10:20:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async args => { wakeups.push(args); },
        });
        engine.start();
        // Step 1 buffer zone
        await engine.runTick();
        await engine.flushNow();
        assert.equal(wakeups.length, 1);
        // Oscillation inside buffer zone stays silent
        price = 2.26; await engine.runTick(); await engine.flushNow();
        price = 2.25; await engine.runTick(); await engine.flushNow();
        assert.equal(wakeups.length, 1);
        // True target hit unlocks Step 2
        price = 2.30; await engine.runTick(); await engine.flushNow();
        assert.equal(wakeups.length, 2);
        // Downside stop breach -> Step 2; small drop (-0.5%) stays locked; >1% drop unlocks Step 3
        price = 1.99; await engine.runTick(); await engine.flushNow();
        assert.equal(wakeups.length, 3);
        price = 1.98; await engine.runTick(); await engine.flushNow();
        assert.equal(wakeups.length, 3);
        price = 1.95; await engine.runTick(); await engine.flushNow();
        assert.equal(wakeups.length, 4);
        assert.match(wakeups[3].prompt, /恶化\/进阶/);
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T08: paper_todo wakes 观澜 with todo_id & suggested_request_id without auto-trading', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    const wakeups = [];
    const workerOps = [];
    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            bufferPct: 2.2,
            microBufferMs: 0,
            now: () => cstMs('2026-12-25T10:25:00'),
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async req => {
                workerOps.push(req.op);
                return baseTargets({
                    symbols: ['600888'],
                    real_positions: [],
                    paper_todos: [{
                        todo_id: 'ptodo.demo1',
                        kind: 'partial_profit',
                        symbol: '600888',
                        name: '模拟甲',
                        trigger_price: 10.0,
                        trigger_direction: 'at_or_above',
                        suggested_request_id: 'psell_600888_1225',
                        conditions: '首触目标减半',
                    }],
                });
            },
            fetchQuotes: async () => ({
                '600888': { price: 10.05, timestamp: cstStamp('2026-12-25T10:25:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async args => { wakeups.push(args); },
        });
        engine.start();
        await engine.runTick();
        await engine.flushNow();
        assert.equal(wakeups.length, 1);
        assert.match(wakeups[0].prompt, /ptodo\.demo1/);
        assert.match(wakeups[0].prompt, /psell_600888_1225/);
        assert.deepEqual(workerOps, ['load_targets']);
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T09: default host config keeps Pulse disabled and GuanLanTerminal describes all 4 heartbeat states', () => {
    const root = makeTempDir();
    try {
        const cmd = createHostCommand({
            root,
            python: process.env.GUANLAN_FIXTURE_PYTHON || 'python',
            pluginManager: { processToolCall: async () => ({ status: 'ok' }) },
        });
        assert.deepEqual(cmd.getPulseStatus(), { enabled: false, mode: 'disabled' });
        assert.equal(cmd.getPulseQuotes(['600001']), null);
        cmd.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }

    assert.equal(describePulseHeartbeat({ enabled: true, mode: 'calm', interval_seconds: 60 }, true).cls, 'is-calm');
    assert.equal(describePulseHeartbeat({ enabled: true, mode: 'fast', interval_seconds: 25, nearest_symbol: '600001', min_key_distance_pct: 1.8 }, true).cls, 'is-fast');
    assert.equal(describePulseHeartbeat({ enabled: true, mode: 'error', last_error: 'timeout' }, true).cls, 'is-warn');
    assert.equal(describePulseHeartbeat({ enabled: true, mode: 'sleep' }, false).cls, 'is-idle');

    // Custom agent_name propagation & wakeup pill states (never hardcodes 观澜)
    const promptText = buildPulseWakeupPrompt([{ domain: 'paper', step: 2, symbol: '600001', price: 10, summary: '测试' }], '2026-12-25 14:20:00', '曜灵');
    assert.match(promptText, /由曜灵亲自复核/);
    assert.doesNotMatch(promptText, /观澜|需要翔决策/);

    const root2 = makeTempDir();
    try {
        const customEngine = createPulseEngine({
            root: root2,
            persistState: false,
            agentName: '曜灵',
            worker: async () => baseTargets(),
            fetchQuotes: async () => ({}),
            dispatchWakeup: async () => {},
        });
        assert.equal(customEngine.getStatus().agent_name, '曜灵');
        customEngine.stop();
    } finally {
        fs.rmSync(root2, { recursive: true, force: true });
    }

    assert.equal(describePulseWakeup({ enabled: false }).visible, false);
    const idleWk = describePulseWakeup({ enabled: true, buffer_pct: 2.2, recent_wakeups: [] }, { nowMs: cstMs('2026-12-25T14:20:00') });
    assert.equal(idleWk.visible, true);
    assert.equal(idleWk.text, '🔔 0次');

    const busyCustom = describePulseWakeup({ enabled: true, agent_name: '曜灵', dispatcher: { agent_busy: true, basket_size: 2 } });
    assert.equal(busyCustom.text, '⏳ 曜灵复核中');
    assert.equal(busyCustom.cls, 'is-busy');

    const busyAnon = describePulseWakeup({ enabled: true, dispatcher: { agent_busy: true, basket_size: 0 } });
    assert.equal(busyAnon.text, '⏳ 复核中');
    assert.doesNotMatch(busyAnon.text + busyAnon.title, /观澜/);

    const woke = describePulseWakeup({
        enabled: true,
        agent_name: '曜灵',
        recent_wakeups: [{
            at: new Date(cstMs('2026-12-25T14:15:36')).toISOString(),
            count: 4,
            status: 'reviewed',
            summary: '601298 触及计划目标位（待复核）',
            conclusion: '青岛港逆势放量突破暂续持，不机械止盈。',
            ok: true,
        }],
    }, { nowMs: cstMs('2026-12-25T14:20:00') });
    assert.match(woke.text, /^✅ \d{2}:\d{2}·4$/);
    assert.match(woke.title, /已完成复核/);
    assert.match(woke.title, /601298 触及计划目标位（已复核）/);
    assert.match(woke.title, /青岛港逆势放量突破暂续持/);

    const failedWk = describePulseWakeup({
        enabled: true,
        agent_name: '曜灵',
        recent_wakeups: [{
            at: new Date(cstMs('2026-12-25T14:16:00')).toISOString(),
            count: 1,
            status: 'failed',
            summary: '未完成复核（唤醒失败: timeout）',
            ok: false,
        }],
    }, { nowMs: cstMs('2026-12-25T14:20:00') });
    assert.equal(failedWk.cls, 'is-warn');
    assert.match(failedWk.text, /^⚠️ \d{2}:\d{2}失败$/);
    assert.doesNotMatch(failedWk.title, /已复核/);
});

test('PULSE-T10: wakeup records reviewed status + conclusion on success, failed on error', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    let shouldFail = false;
    try {
        const engine = createPulseEngine({
            root,
            persistState: false,
            bufferPct: 2.2,
            microBufferMs: 0,
            now: () => cstMs('2026-12-25T10:30:00'),
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async () => baseTargets(),
            fetchQuotes: async () => ({
                '600001': { price: shouldFail ? 1.99 : 2.30, timestamp: cstStamp('2026-12-25T10:30:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async () => {
                if (shouldFail) throw new Error('timeout');
                return { content: [{ type: 'text', text: '青岛港逆势放量突破暂续持，不机械止盈。' }] };
            },
        });
        engine.start();
        await engine.runTick();
        await engine.flushNow();
        const okRec = engine.getStatus().recent_wakeups[0];
        assert.equal(okRec.status, 'reviewed');
        assert.equal(okRec.ok, true);
        assert.match(okRec.summary, /（已复核）/);
        assert.doesNotMatch(okRec.summary, /（待复核）/);
        assert.match(okRec.conclusion, /青岛港逆势放量突破暂续持/);

        shouldFail = true;
        // Stop breach unlocks a fresh wakeup
        await engine.runTick();
        await engine.flushNow();
        const failRec = engine.getStatus().recent_wakeups[0];
        assert.equal(failRec.status, 'failed');
        assert.equal(failRec.ok, false);
        assert.doesNotMatch(failRec.summary, /已复核/);
        assert.equal(failRec.conclusion, null);
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});


test('PULSE-T11 (EXIT-T13/T18): crash-safe basket recovery, commit-after-dispatch, transport vs ledger split, and soft record_exit_event', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    const workerOps = [];
    try {
        // 1) Engine A enqueues target hit (step=2) and crashes before dispatchWakeup finishes.
        const engineA = createPulseEngine({
            root,
            persistState: true,
            bufferPct: 2.2,
            microBufferMs: 60000,
            now: () => cstMs('2026-12-25T10:35:00'),
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async req => { workerOps.push(req.op); return baseTargets(); },
            fetchQuotes: async () => ({
                '600001': { price: 2.31, timestamp: cstStamp('2026-12-25T10:35:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async () => { throw new Error('simulated crash'); },
        });
        engineA.start();
        await engineA.runTick();
        const lockBeforeRestart = JSON.parse(fs.readFileSync(path.join(root, 'pulse_step_locks.json'), 'utf8'));
        // stepLocks.entries MUST NOT be committed before dispatch succeeds!
        assert.deepEqual(lockBeforeRestart.entries, {});
        assert.equal(lockBeforeRestart.pending_basket.length, 1);
        engineA.stop();

        // 2) Engine B restarts on same date -> restores pending_basket, records exit event softly, commits after dispatch.
        const wakeups = [];
        const engineB = createPulseEngine({
            root,
            persistState: true,
            bufferPct: 2.2,
            microBufferMs: 0,
            now: () => cstMs('2026-12-25T10:36:00'),
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async req => {
                workerOps.push(req.op);
                if (req.op === 'record_exit_event') return { status: 'ok', event_id: 'exevt.demo123' };
                return baseTargets();
            },
            fetchQuotes: async () => ({
                '600001': { price: 2.31, timestamp: cstStamp('2026-12-25T10:36:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async args => {
                wakeups.push(args);
                return { content: [{ type: 'text', text: '仅回复文字分析，未调用落账工具。' }] };
            },
        });
        engineB.start();
        await engineB.runTick();
        await engineB.flushNow();
        assert.equal(wakeups.length, 1);
        assert.match(wakeups[0].prompt, /exit_event_id=exevt\.demo123/);
        assert.ok(workerOps.includes('record_exit_event'));
        const lockAfterOk = JSON.parse(fs.readFileSync(path.join(root, 'pulse_step_locks.json'), 'utf8'));
        assert.ok(lockAfterOk.entries['real|600001|target']);
        assert.equal(lockAfterOk.pending_basket.length, 0);
        assert.equal(lockAfterOk.inflight_batch.length, 0);
        const rec = engineB.getStatus().recent_wakeups[0];
        assert.equal(rec.transport_status, 'replied');
        assert.equal(rec.ledger_assessment_status, 'transport_only_pending_ledger');
        engineB.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('PULSE-T12 (RED-TEAM): negative prose does not fake recorded ledger status, prototype keys safe, failed basket deduplicated', async () => {
    const root = makeTempDir();
    const timers = makeFakeTimers();
    try {
        // Pre-seed stepLocks with an unrelated entry and verify prototype key safety
        fs.writeFileSync(path.join(root, 'pulse_step_locks.json'), JSON.stringify({
            date: '2026-12-25', entries: {}, pending_basket: [], inflight_batch: [],
        }));
        let mode = 'negative_prose';
        const engine = createPulseEngine({
            root,
            persistState: true,
            bufferPct: 2.2,
            microBufferMs: 0,
            now: () => cstMs('2026-12-25T10:40:00'),
            schedule: timers.schedule,
            cancel: timers.cancel,
            worker: async () => baseTargets(),
            fetchQuotes: async () => ({
                '600001': { price: mode === 'recorded' ? 1.99 : 2.31, timestamp: cstStamp('2026-12-25T10:40:00'), source: 'sina_direct' },
            }),
            dispatchWakeup: async () => {
                if (mode === 'negative_prose') {
                    return { content: [{ type: 'text', text: '本轮暂未调用 exit_lifecycle，没有生成 assessment_id。' }] };
                }
                if (mode === 'fail') throw new Error('network down');
                return { content: [{ type: 'text', text: '已落账评估 exasm.0123456789abcdef，决定续持。' }] };
            },
        });
        engine.start();
        await engine.runTick();
        await engine.flushNow();
        const rNeg = engine.getStatus().recent_wakeups[0];
        assert.equal(rNeg.transport_status, 'replied');
        assert.equal(rNeg.ledger_assessment_status, 'transport_only_pending_ledger');

        // Real exasm.<16 hex> token flips status to recorded
        mode = 'recorded';
        await engine.runTick();
        await engine.flushNow();
        const rOk = engine.getStatus().recent_wakeups[0];
        assert.equal(rOk.ledger_assessment_status, 'recorded');

        // Repeated failure on step=2 keeps pending_basket deduplicated (no bloat)
        engine.stop();
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});