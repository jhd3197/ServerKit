import assert from 'node:assert/strict';
import test from 'node:test';
import { fromBuildDeployments, isSuccessfulDeploy } from '../deploymentRecords.js';
import { getDeployStatus } from '../serviceTypes.js';

const row = (version, status, extra = {}) => ({
    id: version, version, status, deploy_trigger: 'webhook',
    deploy_completed_at: ['live', 'rolled_back'].includes(status) ? '2026-12-15T07:13:00' : null,
    ...extra,
});
const labels = (rows) => fromBuildDeployments(rows).map((d) => getDeployStatus(d.status).label);

test('every status a Deployment can hold has its own label', () => {
    assert.deepEqual(
        ['pending', 'building', 'deploying', 'live', 'failed', 'rolled_back'].map((s) => getDeployStatus(s).label),
        ['Pending', 'Building', 'Deploying', 'Live', 'Failed', 'Rolled back'],
    );
});

test('a release the next deploy replaced is not shown as rolled back', () => {
    const rows = [row(3, 'live'), row(2, 'failed'), row(1, 'rolled_back')];
    assert.deepEqual(labels(rows), ['Live', 'Failed', 'Replaced']);
    assert.equal(fromBuildDeployments(rows).filter(isSuccessfulDeploy).length, 2);
});

test('a real rollback stays rolled back', () => {
    const rows = [row(3, 'live', { deploy_trigger: 'rollback' }), row(2, 'rolled_back'), row(1, 'rolled_back')];
    assert.deepEqual(labels(rows), ['Live', 'Rolled back', 'Replaced']);
});

test('a release reverted before it finished going live stays rolled back', () => {
    const rows = [row(3, 'live'), row(2, 'rolled_back', { deploy_completed_at: null }), row(1, 'rolled_back')];
    assert.deepEqual(labels(rows), ['Live', 'Rolled back', 'Replaced']);
});

test('reads the commit and trigger fields the API sends', () => {
    const [deploy] = fromBuildDeployments([row(1, 'live', { commit_hash: 'abc1234def' })]);
    assert.equal(deploy.commitSha, 'abc1234def');
    assert.equal(deploy.trigger, 'webhook');
    assert.deepEqual(fromBuildDeployments(undefined), []);
});
