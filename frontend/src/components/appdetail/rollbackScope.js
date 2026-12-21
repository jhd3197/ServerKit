// Follow DeploymentService._rollback_locked in order. A Compose slot can
// still hold the release even when the target has no image tag or commit.
export function rollbackScope(app, target, t) {
    const compose = app?.compose_file && app.root_path && !app.server_id;
    const commit = target.commit_hash?.slice(0, 12);
    if (compose && app.slot_deploys_enabled) {
        return commit
            ? t('app.buildTab.rollbackComposeSlot', 'ServerKit switches traffic to the standby if it holds this release. Otherwise it checks out {{commit}} and rebuilds the Compose services in the other slot.', { commit })
            : t('app.buildTab.rollbackStandby', 'ServerKit can switch traffic only if the standby holds this release. There is no commit to rebuild.');
    }
    if (target.image_tag) {
        const image = target.image_tag;
        return app?.slot_deploys_enabled
            ? t('app.buildTab.rollbackImageSlot', 'ServerKit reuses the standby for {{image}} or starts a new slot with the current environment, then switches traffic.', { image })
            : t('app.buildTab.rollbackImage', 'ServerKit replaces the container with {{image}} using the current environment and managed volumes. Files stored only in the old container will be lost.', { image });
    }
    if (!commit) return null;
    return compose
        ? t('app.buildTab.rollbackCompose', 'ServerKit checks out tracked files at {{commit}}, runs any configured post-deploy script and rebuilds the Compose services.', { commit })
        : t('app.buildTab.rollbackGit', 'ServerKit checks out tracked files at {{commit}} and runs any configured post-deploy script.', { commit });
}
