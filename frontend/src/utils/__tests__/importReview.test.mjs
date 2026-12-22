import assert from 'node:assert/strict';
import test from 'node:test';
import { importReview, importSites, importStep, matchesImportPlan } from '../importReview.js';
import { planImport, runImport } from '../../services/api/imports.js';

const main = { domain: 'example.com', docroot: '/home/alice/public_html', aliases: ['www.example.com'] };
const shop = { domain: 'shop.example.com', docroot: '/home/alice/shop', aliases: [] };
const analysis = {
    sites: [main, shop],
    databases: ['alice_wp', 'alice_shop'].map(name => ({ name, engine: 'mysql' })),
    crontab: ['0 * * * * /home/alice/task'],
};

test('multi-site imports require a specific root and an explicit database choice', () => {
    assert.equal(importReview(analysis).ready, false);
    const draft = importReview(analysis, { domain: shop.domain });
    assert.equal(draft.ready, false);
    assert.deepEqual(draft.options.databases, []);
    const selected = importReview(analysis, {
        domain: shop.domain, databases: ['alice_shop'], skip_crontab: false,
    });
    assert.equal(selected.ready, true);
    assert.deepEqual(selected.options, {
        domain: shop.domain, databases: ['alice_shop'], skip_db: false, skip_crontab: true,
    });
    const switched = importReview(analysis, { domain: main.domain });
    assert.equal(switched.ready, false);
    assert.deepEqual(switched.options.databases, []);
    assert.equal(importReview(analysis, { domain: main.domain, skip_db: true }).ready, true);
});

test('legacy reports collapse aliases and single-root jobs require opt-in', () => {
    const single = {
        domains: [
            { domain: main.domain, docroot: main.docroot },
            { domain: main.aliases[0], docroot: main.docroot + '/' },
        ],
        crontab: analysis.crontab,
        databases: [analysis.databases[0]],
    };
    assert.deepEqual(importSites(single), [main]);
    assert.deepEqual(importReview(single, null).options, {
        domain: main.domain, databases: ['alice_wp'], skip_db: false, skip_crontab: true,
    });
    assert.equal(importReview(single, { skip_crontab: false }).options.skip_crontab, false);
    assert.equal(importReview({ domains: [] }).ready, false);
});

test('refresh rejects stale domains and database names, leaving the choice to the operator', () => {
    assert.equal(importReview(analysis, { domain: 'gone.example.com', skip_db: true }).ready, false);
    assert.equal(importReview(analysis, { domain: shop.domain, databases: ['gone'] }).ready, false);
    const draft = importReview(analysis, { domain: shop.domain, databases: ['alice_shop'] });
    const restored = importReview(analysis, JSON.parse(JSON.stringify(draft.options)));
    assert.deepEqual(restored, draft);
    const plan = { ...shop, databases: ['alice_shop'], cron_count: 0 };
    assert.equal(matchesImportPlan(plan, draft.options), true);
    assert.equal(matchesImportPlan({ ...plan, databases: ['alice_wp'] }, draft.options), false);
    assert.equal(matchesImportPlan({ ...plan, domain: main.domain }, draft.options), false);
    assert.equal(matchesImportPlan({ ...plan, cron_count: 1 }, draft.options), false);
});

test('Plesk sites with no database can still request a files-only plan', () => {
    const site = { domain: 'example.org', docroot: '/home/alice/httpdocs', aliases: [] };
    const { options, ready } = importReview({ sites: [site], format: 'plesk' });
    assert.equal(ready, true);
    assert.deepEqual(options, { domain: site.domain, databases: [], skip_db: true, skip_crontab: true });
});

test('history distinguishes failed analysis from a failed run, including after reload', () => {
    assert.equal(importStep({ status: 'failed', current_step: 'analyze' }), 3);
    assert.equal(importStep({ status: 'analyzed', analysis }, true), 4);
    assert.equal(importStep({ status: 'failed', current_step: 'create_databases', analysis }, true), 5);
    assert.equal(importStep({ status: 'completed' }), 5);
});

test('preflight and run share options, while retry keeps the saved backend selection', async () => {
    const calls = [];
    const api = { request: (path, request) => calls.push([path, request]), planImport, runImport };
    const { options } = importReview(analysis, { domain: main.domain, databases: ['alice_wp'] });
    await api.planImport(17, options);
    await api.runImport(17, null, options);
    await api.runImport(17, 'create_databases', null);
    assert.deepEqual(calls, [
        ['/imports/17/plan', { method: 'POST', body: { options } }],
        ['/imports/17/run', { method: 'POST', body: { options } }],
        ['/imports/17/run', { method: 'POST', body: { from_step: 'create_databases' } }],
    ]);
});
