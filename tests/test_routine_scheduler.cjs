'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const studioStore = require('../studio_store.cjs');
const { createRoutineScheduler, STATE_FILE } = require('../routine_scheduler.cjs');
const { createGuanLanRouter } = require('../ui_routes.cjs');

function makeTempRoot() {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'gl-scheduler-'));
    const tplDir = path.join(root, 'docs', 'task_templates');
    fs.mkdirSync(tplDir, { recursive: true });
    for (const [k, fname] of Object.entries(studioStore.ROUTINE_TEMPLATE_FILES)) {
        const src = path.join(__dirname, '..', 'docs', 'task_templates', fname);
        if (fs.existsSync(src)) fs.copyFileSync(src, path.join(tplDir, fname));
        else fs.writeFileSync(path.join(tplDir, fname), `\`\`\`text\n你是观澜，执行 ${k}，企微=<你的企微userId>\n\`\`\`\n`);
    }
    return root;
}

test('SCHED-T01: 5 routines trigger in exact windows, deduplicate same day/month, funnel 0-Token, blind 0-sample skip', async () => {
    const root = makeTempRoot();
    try {
        const dispatches = [];
        const workerOps = [];
        let blindCount = 0;
        let currentMs = Date.parse('2026-12-25T09:36:00+08:00');
        const cfg = studioStore.readStudioConfig(root, { GUANLAN_ROUTINES_ENABLED: '1' });

        const sched = createRoutineScheduler({
            root,
            config: { ...cfg, wecom_user_id: 'XiangTest88' },
            now: () => currentMs,
            worker: async (req) => {
                workerOps.push(req);
                if (req.op === 'check_trading_day') return { status: 'ok', is_trading_day: true, verified: true, source: 'mock' };
                if (req.op === 'run_funnel_preheat') return { status: 'ok', summary: 'preheat ok' };
                if (req.op === 'prepare_blind_eval') return { status: 'ok', active_count: blindCount, summary: `blind=${blindCount}` };
                return { status: 'ok' };
            },
            dispatchWakeup: async (args) => {
                dispatches.push(args);
                return { status: 'ok', result: args.task_delegation === 'true' ? 'ID: aa-delegation-12345-abcd' : 'ok' };
            },
        });

        // 1. patrol_v4 09:35 slot triggers once, second tick skips
        await sched.runTick();
        await sched.runTick();
        assert.equal(dispatches.length, 1);
        assert.equal(dispatches[0].temporary_contact, 'true');
        assert.equal(dispatches[0].task_delegation, undefined);
        assert.match(dispatches[0].prompt, /【当前预设班次：09:35】/);
        assert.match(dispatches[0].prompt, /XiangTest88/);
        assert.match(dispatches[0].prompt, /系统锁定安全护栏/);

        // 2. funnel_preheat 20:45 runs Python only (0 LLM dispatch!)
        currentMs = Date.parse('2026-12-25T20:46:00+08:00');
        await sched.runTick();
        await sched.runTick();
        assert.equal(workerOps.filter(x => x.op === 'run_funnel_preheat').length, 1);
        assert.equal(dispatches.length, 1);

        // 3. daily_report 21:05 uses async task_delegation
        currentMs = Date.parse('2026-12-25T21:06:00+08:00');
        await sched.runTick();
        assert.equal(dispatches.length, 2);
        assert.equal(dispatches[1].task_delegation, 'true');
        assert.equal(sched.getStatus().jobs.find(j => j.id === 'daily_report').last_run.delegation_id, 'aa-delegation-12345-abcd');

        // 4. blind_eval 21:30 with 0 samples skips LLM (0 Token)
        currentMs = Date.parse('2026-12-25T21:31:00+08:00');
        await sched.runTick();
        assert.equal(dispatches.length, 2);
        assert.equal(sched.getStatus().jobs.find(j => j.id === 'blind_eval').last_run.status, 'skipped_no_samples');

        // 5. blind_eval manual run with active_count=2 dispatches clean temp session
        blindCount = 2;
        const bRes = await sched.runJobNow('blind_eval');
        assert.equal(bRes.status, 'ok');
        assert.equal(dispatches.length, 3);
        assert.equal(dispatches[2].task_delegation, undefined);

        // 6. monthly_review on 2027-01-01 (even if holiday/weekend!) derives prevMonth 2026-12
        currentMs = Date.parse('2027-01-01T20:05:00+08:00');
        await sched.runTick();
        await sched.runTick();
        assert.equal(dispatches.length, 4);
        assert.equal(dispatches[3].task_delegation, 'true');
        assert.match(dispatches[3].prompt, /2026-12/);
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('SCHED-T02 (RED-TEAM): holiday 0-Token skip, wecom redaction, injection block, __KEEP__/CLEAR, long template & re-entrancy guard', async () => {
    const root = makeTempRoot();
    try {
        // 1. Injection into wecom_user_id rejected
        for (const badUid of ['a\nb', 'foo"bar', '<script>', 'x;rm -rf']) {
            const bad = studioStore.saveStudioConfig(root, { wecom_user_id: badUid });
            assert.equal(bad.status, 'rejected');
            assert.equal(bad.reason, 'invalid_wecom_user_id');
        }

        // 2. Save valid secret UID, verify __KEEP__ retains and CLEAR removes
        const okSave = studioStore.saveStudioConfig(root, { wecom_user_id: 'SecretWeComId99', routines_enabled: true });
        assert.equal(okSave.status, 'ok');
        studioStore.saveStudioConfig(root, { wecom_user_id: '__KEEP__', patrol_v4_times: '14:45,09:35,09:35' });
        let loaded = studioStore.readStudioConfig(root);
        assert.equal(loaded.wecom_user_id, 'SecretWeComId99');
        assert.deepEqual(loaded.patrol_v4_times, ['09:35', '14:45']);

        // 3. Invalid patrol_v4_times rejected
        assert.equal(studioStore.saveStudioConfig(root, { patrol_v4_times: '25:99' }).status, 'rejected');
        assert.equal(studioStore.saveStudioConfig(root, { monthly_review_day: 31 }).status, 'rejected');

        // 4. Long daily_report template (>14KB) accepted, safety footer forced, and GET /studio + preview never leak plaintext UID
        const longTpl = '你是观澜，执行日报。<你的企微userId>\n' + 'A'.repeat(15000);
        assert.equal(studioStore.saveStudioConfig(root, { daily_report_prompt_template: longTpl }).status, 'ok');
        const router = createGuanLanRouter({ root, callTool: async () => ({ status: 'success', result: {} }) });
        const studioGet = await router.handlers.handleStudioGet({ query: {} });
        assert.equal(studioGet.config.wecom_user_id, undefined);
        assert.equal(studioGet.config.wecom_user_id_configured, true);
        assert.equal(studioGet.config.wecom_user_id_masked, 'Se***99');
        assert.ok(!JSON.stringify(studioGet).includes('SecretWeComId99'));

        const demoGet = await router.handlers.handleStudioGet({ query: { demo: '1' } });
        assert.equal(demoGet.config.wecom_user_id_masked, '');

        const prev = await router.handlers.handleStudioAction({}, { action: 'preview_prompt', kind: 'daily_report', template: longTpl });
        assert.equal(prev.status, 'ok');
        assert.ok(!prev.rendered.includes('SecretWeComId99'));
        assert.match(prev.rendered, /已配置企微userId·预览已脱敏/);
        assert.match(prev.rendered, /系统锁定安全护栏/);

        // CLEAR removes UID
        studioStore.saveStudioConfig(root, { wecom_user_id: 'CLEAR' });
        assert.equal(studioStore.readStudioConfig(root).wecom_user_id, '');

        // 5. Confirmed holiday skips patrol & daily_report with 0 LLM dispatch
        let dispatches = 0;
        const holidaySched = createRoutineScheduler({
            root,
            config: { ...studioStore.readStudioConfig(root), routines_enabled: true },
            now: () => Date.parse('2026-10-01T09:36:00+08:00'),
            worker: async () => ({ status: 'ok', is_trading_day: false, verified: true, source: 'tushare.trade_cal' }),
            dispatchWakeup: async () => { dispatches += 1; return { status: 'ok' }; },
        });
        await holidaySched.runTick();
        assert.equal(dispatches, 0);
        assert.equal(holidaySched.getStatus().jobs.find(j => j.id === 'patrol_v4').last_run.status, 'skipped_holiday');

        // 6. Re-entrancy guard blocks double-click runJobNow on same job
        let release;
        const slowSched = createRoutineScheduler({
            root,
            config: studioStore.readStudioConfig(root),
            worker: () => new Promise(res => { release = () => res({ status: 'ok', summary: 'done' }); }),
            dispatchWakeup: async () => ({ status: 'ok' }),
        });
        const p1 = slowSched.runJobNow('funnel_preheat');
        const p2 = await slowSched.runJobNow('funnel_preheat');
        assert.equal(p2.status, 'rejected');
        assert.equal(p2.reason, 'job_already_running');
        release();
        const r1 = await p1;
        assert.equal(r1.status, 'ok');
        assert.ok(fs.existsSync(path.join(root, STATE_FILE)));
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('SCHED-T03 (GL-UX-01..04): custom routine CRUD, builtin lock, live step footprint & async delegation lifecycle', async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'gl-sched-ux-'));
    const asyncDir = path.join(root, 'async_res');
    fs.mkdirSync(asyncDir, { recursive: true });
    fs.mkdirSync(path.join(root, 'market_data'), { recursive: true });
    fs.writeFileSync(path.join(root, 'market_data', 'industry_map.json'), JSON.stringify({
        '601298.SH': { name: '青岛港', industry: '港口航运' },
        '002352.SZ': { name: '顺丰控股', industry: '物流' },
    }), 'utf8');
    try {
        // 1. Offline stock name resolution
        assert.equal(studioStore.resolveStockName(root, '601298', '601298'), '青岛港');
        assert.equal(studioStore.formatStockDisplay(root, '002352', ''), '顺丰控股(002352)');

        // 2. Built-in tasks cannot be modified or deleted
        assert.equal(studioStore.deleteCustomRoutine(root, 'daily_report').status, 'rejected');
        assert.equal(studioStore.deleteCustomRoutine(root, 'catalyst').status, 'rejected');
        assert.equal(studioStore.upsertCustomRoutine(root, { id: 'patrol_v4', name: '伪造覆盖' }).status, 'rejected');

        // 3. Create, update, run, and delete a custom routine
        const created = studioStore.upsertCustomRoutine(root, {
            name: '盘前隔夜公告快扫',
            schedule_mode: 'trading_day',
            time: '09:15',
            execution_mode: 'temporary_contact',
            prompt_template: '你是{{agent_name}}，执行{{task_name}}。',
        });
        assert.equal(created.status, 'ok');
        const cid = created.routine.id;
        assert.ok(cid.startsWith('custom_'));
        const rendered = studioStore.renderCustomRoutinePrompt(root, created.routine, created.config, { target_date: '2026-12-28' });
        assert.ok(rendered.includes('盘前隔夜公告快扫'));
        assert.ok(rendered.includes('系统锁定安全护栏'));

        // 4. Async delegation lifecycle: running_async -> tool steps -> completed / timeout_or_failed
        let nowMs = Date.parse('2026-12-28T21:05:00+08:00');
        const sched = createRoutineScheduler({
            root,
            asyncResultsDir: asyncDir,
            now: () => nowMs,
            worker: async (req) => {
                if (req.op === 'check_trading_day') return { verified: true, is_trading_day: true, source: 'mock' };
                return { status: 'ok' };
            },
            dispatchWakeup: async () => '已派发后台委托 aa-delegation-1234567890-test1',
            config: { ...created.config, routines_enabled: true },
        });
        await sched.runJobNow('daily_report');
        let st = sched.getStatus();
        let dr = st.jobs.find(j => j.id === 'daily_report');
        assert.equal(dr.running, true);
        assert.equal(dr.status_code, 'running');
        assert.equal(dr.status_label_cn, '正在执行');

        sched.recordToolStep({ command: 'sell_plan_confirm', symbol: '002352', phase: 'start' });
        sched.recordToolStep({ command: 'sell_plan_confirm', symbol: '002352', phase: 'end', ok: true, durationMs: 220 });
        st = sched.getStatus();
        dr = st.jobs.find(j => j.id === 'daily_report');
        assert.equal(dr.steps.length, 1);
        assert.ok(dr.steps[0].text.includes('顺丰控股(002352)'));

        nowMs += 6 * 60 * 1000;
        fs.writeFileSync(path.join(asyncDir, 'AgentAssistant-aa-delegation-1234567890-test1.json'), JSON.stringify({
            status: 'Succeed',
            message: 'ok',
        }), 'utf8');
        st = sched.getStatus();
        dr = st.jobs.find(j => j.id === 'daily_report');
        assert.equal(dr.running, false);
        assert.equal(dr.status_code, 'completed');
        assert.equal(dr.status_label_cn, '已完成');
        assert.equal(dr.last_run.steps.length, 1);

        // Delete custom routine works cleanly
        const del = studioStore.deleteCustomRoutine(root, cid);
        assert.equal(del.status, 'ok');
        assert.equal(del.config.custom_routines.length, 0);
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});
