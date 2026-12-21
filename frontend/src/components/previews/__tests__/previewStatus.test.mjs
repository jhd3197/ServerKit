import test from 'node:test';
import assert from 'node:assert/strict';
import { previewExpiry, previewRows } from '../previewStatus.js';

const preview = { pr_number: 17, status: 'running', commit_sha: 'abcdef1', url: 'https://pr-17.example.test' };
const requests = { 17: { id: 54, kind: 'preview.create', submittedAt: 1000 } };
const job = { id: '54', runKind: 'job', kind: 'preview.create', status: 'running' };

test('preview expiry treats naive timestamps as UTC while preserving explicit offsets', () => {
    assert.equal(previewExpiry('2026-10-15T15:53:05.123456'), '2026-10-15T15:53:05.123456Z');
    assert.equal(previewExpiry('2026-10-15T15:53:05Z'), '2026-10-15T15:53:05Z');
    assert.equal(previewExpiry('2026-10-15T15:53:05-04:00'), '2026-10-15T15:53:05-04:00');
    assert.equal(previewExpiry(null), null);
    assert.equal(previewExpiry('invalid'), null);
});

test('a failed update keeps the currently served commit, URL and runtime status distinct', () => {
    const failed = { ...job, status: 'failed', error: 'Build failed' };
    const [row] = previewRows([preview], requests, [failed], 70_000);
    assert.equal(row.job.error, 'Build failed');
    assert.equal(row.status, 'running');
    assert.equal(row.commit_sha, preview.commit_sha);
    assert.equal(row.url, preview.url);
    assert.equal(row.refresh, false);
});

test('match only the submitted PR, run type, job kind and job id', () => {
    const other = { ...preview, pr_number: 18 };
    const operations = [
        { ...job, id: '55' },
        { ...job, runKind: 'deployment' },
        { ...job, kind: 'preview.destroy' },
    ];
    const rows = previewRows([preview, other], requests, operations);
    assert.equal(rows[0].job, undefined);
    assert.equal(rows[1].job, undefined);
    const destroy = { ...requests[17], kind: 'preview.destroy' };
    const [row] = previewRows([preview], { 17: destroy }, [...operations, job]);
    assert.equal(row.job, operations[2]);
    assert.equal(row.refresh, true);
});

test('without job access poll during the startup window or a pending build, then stop', () => {
    assert.equal(previewRows([preview], requests, [], 2000)[0].refresh, true);
    assert.equal(previewRows([preview], requests, [], 70_000)[0].refresh, false);
    for (const status of ['queued', 'building']) {
        assert.equal(previewRows([{ ...preview, status }], {}, [])[0].refresh, true);
    }
    assert.equal(previewRows([{ ...preview, status: 'unavailable' }], {}, [])[0].refresh, false);
    assert.deepEqual(previewRows([], requests, [job]), []);
});

test('a reloaded job survives an empty operations feed and supersedes a stale local request', () => {
    const persisted = { id: 'webhook', kind: 'preview.destroy', status: 'pending' };
    const queued = { ...preview, job: persisted };
    assert.equal(previewRows([queued], {}, [])[0].job, persisted);
    const [updated] = previewRows([queued], requests, [job], 70_000);
    assert.equal(updated.job, persisted);
    assert.equal(updated.refresh, true);
    const [pruned] = previewRows([{ ...preview, job: null }], requests, [job], 70_000);
    assert.equal(pruned.job, null);
    assert.equal(pruned.refresh, false);
});
