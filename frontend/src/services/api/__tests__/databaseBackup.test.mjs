import assert from 'node:assert/strict';
import test from 'node:test';
import { backupDatabase, restoreDatabase } from '../system.js';

test('backup and restore preserve non-default database destinations', async () => {
    const requests = [];
    const api = { request: (path, request) => requests.push({ path, ...request }) };
    const target = ['postgresql', 'shop', 'owner', null, 'staging', 5544];
    const destination = {
        db_type: 'postgresql', db_name: 'shop', user: 'owner', password: null, host: 'staging', port: 5544,
    };
    await backupDatabase.call(api, ...target);
    await restoreDatabase.call(api, 'shop.sql.gz.enc', ...target);
    assert.deepEqual(requests, [
        { path: '/backups/database', method: 'POST', body: destination },
        { path: '/backups/restore/database', method: 'POST', body: { backup_path: 'shop.sql.gz.enc', ...destination, container: null } },
    ]);
});

test('restoring a container backup sends its container', async () => {
    // Without it the server restores with host tools against localhost,
    // possibly over a host database that has the same name.
    const requests = [];
    const api = { request: (path, request) => requests.push({ path, ...request }) };
    await restoreDatabase.call(api, 'shop.sql.gz', 'postgresql', 'shop', 'app', null, '', null, 'shop-db-1');
    assert.equal(requests[0].path, '/backups/restore/database');
    assert.equal(requests[0].body.container, 'shop-db-1');
});
