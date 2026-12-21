// The policy editor with synthetic local API responses, including a stale preview.
import assert from 'node:assert/strict';
import { createServer } from 'vite';
import { chromium } from 'playwright';

const server = await createServer({ server: { host: '127.0.0.1', port: 0, open: false } });
let browser;
try {
    await server.listen();
    browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
    for (const width of [1280, 390]) {
        const page = await browser.newPage({ viewport: { width, height: 900 } });
        page.setDefaultTimeout(12000);
        const errors = [];
        const saved = [];
        let serial = 0;
        page.on('pageerror', (error) => errors.push(error.message));
        await page.addInitScript(() => localStorage.setItem('access_token', 'synthetic-fixture'));
        await page.route('**/api/v1/**', async (route) => {
            const request = route.request();
            const pathname = new URL(request.url()).pathname;
            let json = {};
            if (pathname.endsWith('/auth/me')) json = { user: { id: 1, username: 'operator', role: 'admin' } };
            if (pathname.endsWith('/auth/setup-status')) json = { needs_setup: false };
            if (pathname.endsWith('/traffic-protection/preview')) {
                json = { policy: request.postDataJSON().policy, diff: '+ limit_req_dry_run on;', changed: true, digest: String(++serial) };
            } else if (pathname.endsWith('/traffic-protection')) {
                if (request.method() === 'PUT') {
                    const body = request.postDataJSON();
                    assert.equal(body.digest, String(serial));
                    saved.push(body.policy.mode);
                    json = { success: true, policy: body.policy };
                } else {
                    json = { available: true, policy: { mode: 'off', prefix: '/', probe_path: '/', rate: 10, burst: 20, concurrency: 50 },
                        bounds: { rate: [1, 1000], burst: [1, 2000], concurrency: [1, 10000] } };
                }
            } else if (pathname.endsWith('/requests')) {
                const sample = (observed) => ({ coverage: { state: 'partial' },
                    summary: { protection: { groups: { public: { observed, would_reject: 12 } } } } });
                const interval = { from: '2026-12-20T10:01:00Z', until: '2026-12-20T10:06:00Z', minutes: 5 };
                json = { ...sample(994), policy_windows: [
                    { ...sample(321), ...interval, revision: '0123456789', mode: 'off' },
                    { ...sample(245), ...interval, revision: 'abcde12345', mode: 'observe' },
                ] };
            }
            await route.fulfill({ json });
        });
        await page.goto(server.resolvedUrls.local[0] + 'tests/browser/settings-ui.html?pane=traffic');
        const button = (name) => page.getByRole('button', { name, exact: true });
        await page.getByText('321', { exact: true }).waitFor();
        await page.getByText('Previous', { exact: true }).click();
        await page.getByText('245', { exact: true }).waitFor();
        await page.getByText('All policies', { exact: true }).click();
        await page.getByText('994', { exact: true }).waitFor();
        await page.getByText(/Coverage is incomplete/).waitFor();
        await button('Preview changes').click();
        await button('Apply policy').waitFor();
        await page.getByLabel('Public path and subpaths').fill('/store');
        assert.equal(await button('Apply policy').count(), 0);
        await button('Preview changes').click();
        await button('Apply policy').click();
        await page.getByText('Active mode · Observe').waitFor();
        await page.getByRole('tab', { name: 'Enforce' }).click();
        await button('Preview changes').click();
        await button('Apply policy').click();
        await button('Enforce').click();
        await page.getByText('Active mode · Enforce').waitFor();
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
        const downloading = page.waitForEvent('download');
        await button('Export active limits').click();
        const stream = await (await downloading).createReadStream();
        const chunks = [];
        for await (const chunk of stream) chunks.push(chunk);
        const profile = JSON.parse(Buffer.concat(chunks).toString());
        assert.deepEqual(profile, { kind: 'serverkit-traffic', version: 1, rate: 10, burst: 20, concurrency: 50 });
        await page.getByLabel('Public path and subpaths').fill('/news');
        await page.getByLabel('Verification path (HEAD)').fill('/ready');
        await button('Preview changes').click();
        await button('Apply policy').waitFor();
        const loadProfile = async (data) => {
            const chooser = page.waitForEvent('filechooser');
            await button('Import limits').click();
            await (await chooser).setFiles({
                name: 'limits.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(data)),
            });
        };
        await loadProfile({ ...profile, mode: 'enforce' });
        await page.getByText(/Choose a version 1 ServerKit/).waitFor();
        assert.equal(await button('Apply policy').count(), 0);
        await loadProfile({ ...profile, rate: 7 });
        await page.getByText(/Limits loaded for observation/).waitFor();
        assert.equal(await page.getByLabel('Requests per second per IP').inputValue(), '7');
        assert.equal(await page.getByLabel('Public path and subpaths').inputValue(), '/news');
        assert.equal(await page.getByLabel('Verification path (HEAD)').inputValue(), '/ready');
        assert.equal(await page.getByRole('tab', { name: 'Observe' }).getAttribute('aria-selected'), 'true');
        assert.deepEqual(saved, ['observe', 'enforce']);
        await page.getByRole('tab', { name: 'Off' }).click();
        await button('Preview changes').click();
        await button('Remove protection').click();
        await page.getByText('Active mode · Off').waitFor();
        assert.deepEqual(saved, ['observe', 'enforce', 'off']);
        assert.deepEqual(errors, []);
        await page.close();
    }
    console.log('Traffic policy editor passed at desktop and mobile widths.');
} finally {
    await browser?.close();
    await server.close();
}
