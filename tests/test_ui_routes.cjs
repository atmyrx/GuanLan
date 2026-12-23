'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');

const { createGuanLanRouter, createSingleFlightCache } = require('../ui_routes.cjs');

function createMiniApp() {
    const routes = [];
    const middlewares = [];
    return {
        all(pattern, handler) { routes.push({ method: 'ALL', pattern, handler }); },
        get(pattern, handler) { routes.push({ method: 'GET', pattern, handler }); },
        use(prefix, handler) { middlewares.push({ prefix, handler }); },
        listen(port, host, cb) {
            const server = http.createServer(async (req, res) => {
                const urlObj = new URL(req.url, `http://${req.headers.host || '127.0.0.1'}`);
                req.path = urlObj.pathname;
                req.query = Object.fromEntries(urlObj.searchParams.entries());
                req.params = {};
                res.status = (code) => { res.statusCode = code; return res; };
                res.json = (obj) => {
                    res.setHeader('Content-Type', 'application/json; charset=utf-8');
                    res.end(JSON.stringify(obj));
                };
                res.redirect = (code, loc) => {
                    res.statusCode = code;
                    res.setHeader('Location', loc);
                    res.end();
                };

                for (const r of routes) {
                    if (r.method !== 'ALL' && r.method !== req.method) continue;
                    if (r.pattern === req.path) {
                        await r.handler(req, res);
                        return;
                    }
                    if (r.pattern === '/guanlan/api/stock/:symbol' && req.path.startsWith('/guanlan/api/stock/')) {
                        req.params.symbol = decodeURIComponent(req.path.slice('/guanlan/api/stock/'.length));
                        await r.handler(req, res);
                        return;
                    }
                    if (r.pattern === '/guanlan/api/*' && req.path.startsWith('/guanlan/api/')) {
                        await r.handler(req, res);
                        return;
                    }
                }
                for (const m of middlewares) {
                    if (req.path === m.prefix || req.path.startsWith(m.prefix + '/')) {
                        req.path = req.path.slice(m.prefix.length) || '/';
                        await m.handler(req, res);
                        return;
                    }
                }
                res.statusCode = 404;
                res.end('Not Found');
            });
            server.listen(port, host, () => cb(server));
            return server;
        },
    };
}

function makeFixtureRoot() {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'guanlan-ui-test-'));
    fs.mkdirSync(path.join(dir, 'ui', 'vendor'), { recursive: true });
    fs.mkdirSync(path.join(dir, 'market_data'), { recursive: true });
    fs.writeFileSync(path.join(dir, 'ui', 'index.html'), '<!doctype html><html><body>OK</body></html>');
    fs.writeFileSync(path.join(dir, 'account.json'), JSON.stringify({
        total_capital: 20000, available_cash: 8000, cumulative_dividends: 120, updated: '2026-12-11',
    }));
    fs.writeFileSync(path.join(dir, 'positions.json'), JSON.stringify({
        updated: '2026-12-11',
        positions: [{
            position_id: 'pos.real.1', symbol: '600600', name: '青岛啤酒',
            cost: 55.2, shares: 100, stop_loss: 54.6, target: 59.5, status: 'active', entry_date: '2026-12-01',
        }],
    }));
    fs.writeFileSync(path.join(dir, 'trades.json'), JSON.stringify([
        { symbol: '600600', name: '青岛啤酒', action: 'buy', price: 55.2, shares: 100, date: '2026-12-01', reason: 'test' },
    ]));
    fs.writeFileSync(path.join(dir, 'watchlist.json'), JSON.stringify({
        updated: '2026-12-11', stocks: [{ symbol: '600036', name: '招商银行' }],
    }));
    fs.writeFileSync(path.join(dir, 'paper_account.json'), JSON.stringify({
        paper_capital: 500000, available_cash: 450000, updated: '2026-12-11',
    }));
    fs.writeFileSync(path.join(dir, 'paper_positions.json'), JSON.stringify({
        updated: '2026-12-11',
        positions: [{
            symbol: '603871', name: '嘉友国际', group: 'exp', intent: 'trend_follow',
            cost: 12.5, shares: 1000, stop_loss: 11.85, target: 14.2, status: 'active',
        }],
    }));
    fs.writeFileSync(path.join(dir, 'paper_trades.jsonl'), JSON.stringify({
        action: 'buy', symbol: '603871', group: 'exp', price: 12.5, shares: 1000, date: '2026-12-10',
    }) + '\n');
    fs.writeFileSync(path.join(dir, 'real_exit_plans.jsonl'), JSON.stringify({
        position_id: 'pos.real.1', symbol: '600600', state: 'confirmed', version: 3,
        hard_stop: 54.6, target: 59.5, target_action: 'review', confirmation: 'intraday',
        thesis: '消费稳定', invalidation: '跌破54.6',
    }) + '\n');
    fs.writeFileSync(path.join(dir, 'real_lifecycle.jsonl'), JSON.stringify({
        event_id: 'evt.1', event_type: 'POSITION_OPENED', symbol: '600600', recorded_at: '2026-12-01T10:00:00+08:00',
    }) + '\n');
    fs.writeFileSync(path.join(dir, 'judgments.jsonl'), JSON.stringify({
        judgment_id: 'jdg.real.1', timestamp: '2026-12-10T21:15:00+08:00', symbol: '002352',
        domain: 'real', record_kind: 'directional_forecast', direction: 'up', probability: 0.6,
        time_window_end: '2026-12-18', planned_entry: 33.3, stop_loss: 31.99, target: 35.8,
        thesis: '顺丰正式推荐', invalidation: '跌破31.99',
    }) + '\n');
    fs.writeFileSync(path.join(dir, 'results.jsonl'), '');
    fs.writeFileSync(path.join(dir, 'reviews.jsonl'), JSON.stringify({
        review_id: 'rev.1', symbol: '600600', domain: 'real',
        process_evaluation: { plan_adherence: 'followed_plan' }, lesson_hypothesis: '纪律良好',
    }) + '\n');
    fs.writeFileSync(path.join(dir, 'market_data', 'final_pool_20261210.json'), JSON.stringify({
        meta: { trade_date: '20261210', l1: 1700, l2: 260, fina_pool: 350, final: 1 },
        items: [{ code: '002352.SZ', name: '顺丰控股', industry: '仓储物流' }],
    }));
    return dir;
}

test('single-flight cache deduplicates concurrent calls and honors forceRefresh', async () => {
    const cache = createSingleFlightCache();
    let calls = 0;
    const loader = async () => {
        calls += 1;
        await new Promise(r => setTimeout(r, 20));
        return { v: calls };
    };
    const [a, b] = await Promise.all([
        cache.get('k', 5000, loader),
        cache.get('k', 5000, loader),
    ]);
    assert.equal(calls, 1);
    assert.equal(a.data.v, 1);
    assert.equal(b.data.v, 1);

    const c = await cache.get('k', 5000, loader, { forceRefresh: true });
    assert.equal(calls, 2);
    assert.equal(c.data.v, 2);
});

test('all 8 readonly APIs, validation, 405 write block, and path traversal guard', async () => {
    const root = makeFixtureRoot();
    const mockCallTool = async (args) => {
        if (args.command === 'index_realtime') {
            return { status: 'success', result: { indices: [{ code: 'sh000300', name: '沪深300', price: 4016.95, pct_chg: 0.53 }] } };
        }
        if (args.command === 'market_check') {
            return { status: 'success', result: { close: 4016.95, pct_chg: 0.53, risk_factor: 0.7, trend: '震荡' } };
        }
        if (args.command === 'self_check') {
            return { status: 'success', result: { verdict: 'MATCH', declared_version: '4.8.1', manifest_registered: 34, code_branches: 71 } };
        }
        if (args.command === 'batch_quotes') {
            return { status: 'success', result: { '600600': { '最新价': 59.1, '涨跌幅': 0.5 }, '603871': { '最新价': 12.6, '涨跌幅': 0.8 } } };
        }
        if (args.command === 'calibration_report') {
            return { status: 'success', result: { directional: { matched: 5, brier_score: 0.21 } } };
        }
        if (args.command === 'sector_rotation') {
            return { status: 'success', result: { all_industries: [{ industry: '食品饮料', chg_5d: 2.1 }] } };
        }
        if (args.command === 'daily_reconcile') {
            return { status: 'success', result: { status: 'PASS' } };
        }
        if (args.command === 'audit_queue') {
            return { status: 'success', result: { status: 'ok', unlinked_fills: [] } };
        }
        if (args.command === 'kline_indicators') {
            return {
                status: 'success',
                result: {
                    indicators: { '收盘': 59.1, RSI: 72.1, ATR: 1.4 },
                    summary: { '均线排列': '多头排列' },
                    bars: [{ time: '2026-12-01', open: 55, high: 56, low: 54.8, close: 55.2, ma20: 54.5 }],
                },
            };
        }
        if (args.command === 'capital_flow') {
            return { status: 'success', result: { recent_5days: [{ trade_date: '2026-12-10', large_plus_extra_large_net: 1200, active_order_net: 800 }] } };
        }
        if (args.command === 'stock_info') {
            return { status: 'success', result: { '名称': '青岛啤酒', '行业': '啤酒', PE_TTM: 18.4, PB: 2.48 } };
        }
        return { status: 'success', result: {} };
    };

    const app = createMiniApp();
    const router = createGuanLanRouter({ root, callTool: mockCallTool });
    router.mount(app);

    const server = await new Promise(resolve => app.listen(0, '127.0.0.1', resolve));
    const port = server.address().port;
    const base = `http://127.0.0.1:${port}`;

    try {
        // 1. Static index
        const idx = await fetch(`${base}/guanlan/`);
        assert.equal(idx.status, 200);
        assert.match(await idx.text(), /OK/);

        // 2. All 8 GET endpoints
        for (const ep of [
            '/guanlan/api/overview',
            '/guanlan/api/real',
            '/guanlan/api/paper',
            '/guanlan/api/calibration',
            '/guanlan/api/market',
            '/guanlan/api/blotter',
            '/guanlan/api/health',
            '/guanlan/api/stock/600600',
        ]) {
            const r = await fetch(base + ep);
            assert.equal(r.status, 200, `Expected 200 for ${ep}`);
            const body = await r.json();
            assert.equal(body.status, 'ok', `Expected status=ok for ${ep}`);
        }

        // Verify real position alert_state (59.1 vs 59.5 -> near_target)
        const realBody = await (await fetch(`${base}/guanlan/api/real`)).json();
        assert.equal(realBody.positions[0].alert_state, 'near_target');

        // 3. Invalid params -> 400
        assert.equal((await fetch(`${base}/guanlan/api/stock/INVALID`)).status, 400);
        assert.equal((await fetch(`${base}/guanlan/api/calibration?month=2026-13-01`)).status, 400);

        // 4. Write methods blocked -> 405
        assert.equal((await fetch(`${base}/guanlan/api/real`, { method: 'POST' })).status, 405);
        assert.equal((await fetch(`${base}/guanlan/api/health`, { method: 'DELETE' })).status, 405);

        // 5. Path traversal blocked -> 403/404 (never serves parent files)
        const trav = await fetch(`${base}/guanlan/..%2Faccount.json`);
        assert.ok(trav.status === 403 || trav.status === 404);
    } finally {
        server.close();
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('mountApi serves namespaced /api/* endpoints for /api/plugins/GuanLan', async () => {
    const root = makeFixtureRoot();
    const mockCallTool = async (args) => {
        if (args.command === 'self_check') {
            return { status: 'success', result: { verdict: 'MATCH', declared_version: '5.0.0', manifest_registered: 39, code_branches: 76 } };
        }
        return { status: 'success', result: {} };
    };
    const app = createMiniApp();
    const router = createGuanLanRouter({ root, callTool: mockCallTool });
    router.mountApi(app);

    const server = await new Promise(resolve => app.listen(0, '127.0.0.1', resolve));
    const port = server.address().port;
    const base = `http://127.0.0.1:${port}`;
    try {
        const okRes = await fetch(`${base}/api/health`);
        assert.equal(okRes.status, 200);
        const okBody = await okRes.json();
        assert.equal(okBody.status, 'ok');

        const postRes = await fetch(`${base}/api/health`, { method: 'POST' });
        assert.equal(postRes.status, 405);
        const postBody = await postRes.json();
        assert.equal(postBody.reason, 'read_only_endpoint_get_only');

        const nfRes = await fetch(`${base}/api/nonexistent`);
        assert.equal(nfRes.status, 404);
        const nfBody = await nfRes.json();
        assert.equal(nfBody.reason, 'unknown_guanlan_api_endpoint');
    } finally {
        server.close();
        fs.rmSync(root, { recursive: true, force: true });
    }
});
