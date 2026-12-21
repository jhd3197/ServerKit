import assert from 'node:assert/strict';
import test from 'node:test';
import { rollbackScope } from '../rollbackScope.js';

const t = (_, fallback, values) => fallback.replace(/{{(\w+)}}/g, (_, name) => values[name]);
const image = { image_tag: 'demo:v4', commit_hash: '0123456789abcdef' };
const git = { commit_hash: image.commit_hash };
const compose = { root_path: '/app/demo', compose_file: 'compose.yml' };
const slots = { slot_deploys_enabled: true };

test('image takes precedence over a commit and distinguishes replacement from standby reuse', () => {
    const replace = rollbackScope({}, image, t);
    assert.match(replace, /demo:v4/);
    assert.match(replace, /current environment and managed volumes/);
    assert.match(replace, /old container will be lost/);
    assert.doesNotMatch(replace, /checks out/);
    assert.match(rollbackScope(slots, image, t), /standby for demo:v4/);
});

test('Git explains tracked file changes and scripts, with rebuilds only for local Compose', () => {
    assert.match(rollbackScope({}, git, t), /tracked files at 0123456789ab .*post-deploy script/);
    assert.match(rollbackScope(compose, git, t), /rebuilds the Compose services/);
    assert.doesNotMatch(rollbackScope({ ...compose, server_id: 'remote' }, git, t), /Compose/);
    assert.equal(rollbackScope(compose, {}, t), null);
});

test('local Compose slots take precedence and can reuse a standby without a commit', () => {
    const app = { ...compose, ...slots };
    assert.match(rollbackScope(app, image, t), /checks out 0123456789ab and rebuilds/);
    assert.match(rollbackScope(app, {}, t), /only if the standby/);
    assert.equal(rollbackScope(slots, {}, t), null);
});
