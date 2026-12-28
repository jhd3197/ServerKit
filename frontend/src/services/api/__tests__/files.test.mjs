import assert from 'node:assert/strict';
import test from 'node:test';
import { downloadFile } from '../files.js';

// GHSA-f222-58mp-4qjr: the download opened a URL with the access token in it,
// and nginx and gunicorn log every URL.
test('a download saves the file without putting the access token in a URL', async (t) => {
    const saved = [];
    const anchor = { style: {}, click() { saved.push(anchor.download); } };
    globalThis.document = {
        createElement: () => anchor,
        body: { appendChild() {}, removeChild() {} },
    };
    globalThis.window = { open: (url) => assert.fail(`opened ${url}`) };
    t.after(() => { delete globalThis.document; delete globalThis.window; });

    const requested = [];
    await downloadFile.call({
        baseUrl: '/api/v1',
        getToken: () => 'SECRET-TOKEN',
        getFileBlob: async (path) => { requested.push(path); return new Blob(['report']); },
    }, '/var/www/site/report.txt');

    assert.deepEqual(requested, ['/var/www/site/report.txt']);
    assert.deepEqual(saved, ['report.txt']);
    assert.equal(anchor.href.includes('SECRET-TOKEN'), false);
});

test('a refused download reaches the caller instead of failing in a new tab', async () => {
    const refused = { getFileBlob: async () => { throw new Error('Access denied'); } };
    await assert.rejects(downloadFile.call(refused, '/var/log/auth.log'), /Access denied/);
});
