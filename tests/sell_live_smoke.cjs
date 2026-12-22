'use strict';

const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { performance } = require('node:perf_hooks');
const { createHostCommand } = require('../sell_host_command.cjs');

const SOURCES = [
    'main.py', 'gl_config.py', 'real_ledger.py', 'ledger_batch.py',
    'ledger_recovery.py', 'ledger_io.py', 'sell_exit_plan.py', 'sell_checker.py',
    'sell_check_service.py', 'sell_market_evidence.py', 'sell_market_worker.py',
    'sell_execution_evidence.py', 'sell_review_evidence.py',
    'sell_event_cache.py', 'sell_event_evidence.py', 'sell_event_search.py',
    'sell_host_check_worker.py', 'sell_host_evidence_worker.py',
];

async function runLiveSmoke({ source, python, environment, pluginManager, context }) {
    const started = performance.now();
    const root = await fs.mkdtemp(path.join(os.tmpdir(), 'guanlan-sell-live-'));
    const symbol = '600519';
    const positionId = 'pos.real.public-sell-fixture';
    const position = JSON.stringify({ positions: [{
        symbol, name: '贵州茅台', position_id: positionId, status: 'active',
        shares: 100, cost: 1500, stop_loss: 1400,
    }] });
    const calls = [];
    try {
        await Promise.all(SOURCES.map(name => fs.copyFile(
            path.join(source, name), path.join(root, name),
        )));
        await fs.writeFile(path.join(root, 'positions.json'), position, 'utf8');
        await fs.writeFile(path.join(root, 'trades.json'), '[]', 'utf8');

        const command = createHostCommand({
            root, python, environment: { ...environment, GUANLAN_SELL_PLAN_ENABLED: '1' },
            pluginManager: {
                async processToolCall(provider, args, requestIp, sourceNode) {
                    calls.push(provider);
                    return pluginManager.processToolCall(provider, args, requestIp, sourceNode);
                },
            },
            checkEnabled: true, searchEnabled: true,
        });
        const saved = await command({
            action: 'sell_plan_confirm', symbol,
            params: {
                confirm: true, domain: 'real', position_id: positionId, expected_version: 0,
                thesis: 'Synthetic exit-plan validation only.',
                invalidation: 'Synthetic confirmation rule only.',
                hard_stop: 1400, confirmation: 'close',
            },
        }, context);
        if (saved?.status !== 'confirmed' || saved.plan?.version !== 1) {
            return { status: 'partial', reason: 'fixture_plan_confirmation_failed' };
        }

        const checked = await command({
            action: 'sell_check', symbol, params: { force_refresh: true },
        }, context);
        const ledgerUnchanged =
            await fs.readFile(path.join(root, 'positions.json'), 'utf8') === position
            && await fs.readFile(path.join(root, 'trades.json'), 'utf8') === '[]';
        const elapsedMs = Math.round(performance.now() - started);
        const leadCount = checked?.events?.leads?.length || 0;
        const callsValid = calls[0] === 'YouSearch' && calls.length <= 2
            && (calls.length === 1 || calls[1] === 'TavilySearch');
        const planReadBack = checked?.exit_plan?.plan?.version === 1
            && checked?.strategy_signal?.trigger_price === 1400;
        const priceReady = checked?.execution?.status === 'in_window'
            && Number.isFinite(checked.execution.reference_price)
            && checked.execution.reference_price > 0
            && typeof checked.execution.reference_observed_at === 'string'
            && Number.isFinite(Date.parse(checked.execution.reference_observed_at))
            && Date.now() - Date.parse(checked.execution.reference_observed_at) >= 0
            && Date.now() - Date.parse(checked.execution.reference_observed_at) <= 120000
            && checked.execution.broker_sellable_status === 'unknown';
        const review = checked?.review_evidence;
        const groups = review?.groups || {};
        const reviewReady = review?.status === 'collected'
            && ['fundamental_review', 'recent_price_volume', 'recent_moneyflow',
                'event_calendar', 'industry_concentration'].every(key => groups[key])
            && (groups.recent_price_volume?.rows?.length || 0) > 0;
        const reportReady = checked?.status === 'ok' && planReadBack && ledgerUnchanged
            && priceReady && reviewReady && callsValid && elapsedMs <= 240000;
        return {
            status: reportReady && leadCount > 0 ? 'passed' : 'partial',
            scope: 'public_symbol_synthetic_ledger_only',
            elapsed_ms: elapsedMs, plan_read_back: planReadBack,
            ledger_unchanged: ledgerUnchanged, search_calls: calls,
            market_status: checked?.market_acquisition?.status ?? null,
            price_ready: priceReady,
            quote_observed_at: checked?.execution?.reference_observed_at ?? null,
            review_ready: reviewReady,
            review_status: review?.status ?? null,
            review_coverage: Object.fromEntries(Object.entries(groups).map(([key, value]) => [
                key, key === 'event_calendar'
                    ? Object.fromEntries(Object.entries(value).map(([endpoint, item]) => [
                        endpoint, item.status,
                    ]))
                    : value.status,
            ])),
            signal_status: checked?.strategy_signal?.status ?? null,
            event_status: checked?.events?.status ?? null,
            event_provider: checked?.events?.provider ?? null,
            unverified_lead_count: leadCount,
        };
    } finally {
        await fs.rm(root, { recursive: true, force: true });
    }
}

module.exports = { runLiveSmoke };