import { test } from 'node:test';
import assert from 'node:assert/strict';
import { confirmsConnection, isConnectedTarget, recipeTargetBlocker, serverTargets } from '../serverTargets.js';
import { installSetupExtensions } from '../setupExtensions.js';
import {
    loadSetupChecks, matchingChecks, readSetupProgress, rememberFirstService, saveSetupProgress, setupProgressKey,
} from '../setupProgress.js';

const first = { id: '72876579-3636-43f8-b389-7575b8812b85', status: 'online', is_connected: true };
const second = { id: 'd8d2c440-c745-44ff-82da-23abe5cedf65', status: 'online', is_connected: false };

test('both fleet selectors accept real arrays and retain UUIDs, separating invalid, empty and disconnected', () => {
    for (const data of [[first, second], { servers: [first, second] }]) {
        assert.deepEqual(serverTargets(data), [first, second]);
        assert.deepEqual(serverTargets(data).filter(isConnectedTarget), [first]);
    }
    assert.deepEqual(serverTargets([]), []);
    assert.throws(() => serverTargets({ error: 'Failed' }), TypeError);
    const recipe = { capabilities: ['apply:container.run'] };
    assert.equal(recipeTargetBlocker(first, recipe), null);
    assert.equal(recipeTargetBlocker(second, recipe), 'offline');
    assert.equal(recipeTargetBlocker({ ...first, permission_level_effective: 'monitor' }, recipe), 'monitor');
    assert.equal(recipeTargetBlocker({ ...first, management_mode: 'observed' }, recipe), 'observed');
});

test('only the intended connected agent completes the server walkthrough', () => {
    assert.equal(confirmsConnection(first, second.id), false);
    assert.equal(confirmsConnection(second, second.id), false);
    assert.equal(confirmsConnection({ id: first.id, status: 'online' }, first.id), false);
    assert.equal(confirmsConnection(first, first.id), true);
});

test('a failed extension is named and retried independently of successful and overlapping installs', async () => {
    const installed = [];
    const previous = {};
    const options = {
        api: {
            installBuiltinExtension: async slug => installed.push(slug),
            installRegistryExtension: async () => { throw new Error('Unavailable'); },
        },
        recommendations: [{ slug: 'one' }, { slug: 'two' }, { slug: 'omit' }],
        checked: new Set(['one', 'two']),
        posture: [{ slug: 'two', display_name: 'Second', source: 'registry' }],
        previous,
        setStatus: (slug, status) => { previous[slug] = status; },
    };
    assert.deepEqual(await installSetupExtensions(options), {
        installed: ['one'], failed: ['Second'], postureReady: false,
    });
    options.api.installRegistryExtension = async slug => installed.push(slug);
    const result = { installed: ['one', 'two'], failed: [], postureReady: true };
    assert.deepEqual(await installSetupExtensions(options), result);
    assert.deepEqual(await installSetupExtensions(options), result);
    assert.deepEqual(installed, ['one', 'two']);
});

test('the first-service checklist is scoped to the user and workspace, and stays dismissed', (t) => {
    const values = new Map();
    const original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
        getItem: key => values.get(key), setItem: (key, value) => values.set(key, value),
        removeItem: key => values.delete(key),
    } });
    t.after(() => {
        if (original) Object.defineProperty(globalThis, 'localStorage', original);
        else delete globalThis.localStorage;
    });
    const key = setupProgressKey(1, 7);
    saveSetupProgress(key, { failed: ['Second'] });
    rememberFirstService(key, { app: { id: 4 }, deploy_job_id: 'a' });
    rememberFirstService(key, { app_id: 7, job_id: 'another' });
    assert.deepEqual(readSetupProgress(key), { failed: ['Second'], appId: 4, jobId: 'a' });
    assert.equal(readSetupProgress(setupProgressKey(2, 7)), null);
    assert.equal(readSetupProgress(setupProgressKey(1, 9)), null);
    saveSetupProgress(key, null);
    rememberFirstService(key, { app_id: 7 });
    assert.equal(readSetupProgress(key), null);
});

test('HTTP checks must be recent and match an attached domain', () => {
    const now = Date.parse('2026-12-18T19:00:00Z');
    const check = { check_type: 'http', check_target: 'https://shop.example/health', last_check_at: '2026-12-18T18:59:30' };
    assert.deepEqual(matchingChecks([{ name: 'shop.example' }], [
        check, { ...check, is_paused: true }, { ...check, check_target: 'https://shop.example.fake' },
        { ...check, last_check_at: null }, { ...check, last_check_at: '2026-12-10T19:00:00Z' },
    ], now), [check]);
});

test('a queued job is distinct from a successful monitor, TLS and a real restore drill', async () => {
    const api = { getDeploymentJob: async () => ({ job: { status: 'pending' } }) };
    assert.deepEqual(await loadSetupChecks(api, { jobId: 'j' }), { job: { status: 'pending' } });
    const domain = { name: 'shop.example', ssl_enabled: false };
    api.getAppRelatedResources = async () => ({ domains: [domain], backup: { last_status: 'success' } });
    api.getMonitors = async () => ({ monitors: [] });
    api.getBackupPolicy = async () => ({ restore_proof: { badge: 'never' } });
    const result = await loadSetupChecks(api, { appId: 42 });
    assert.deepEqual([result.https, result.up, result.drill], [false, null, 'never']);
    domain.ssl_enabled = true;
    api.getMonitors = async () => ({ monitors: [{
        check_type: 'http', check_target: 'https://shop.example/health',
        last_check_at: new Date().toISOString(), status: 'operational',
    }] });
    api.getBackupPolicy = async () => ({ restore_proof: { badge: 'ok' } });
    const success = await loadSetupChecks(api, { appId: 42 });
    assert.deepEqual([success.https, success.up, success.drill], [true, true, 'ok']);
});
