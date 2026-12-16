// Shapes the rows of GET /builds/apps/:id/deployments for the service page
// (Overview and Events). Pure, so `node --test` can cover it.

/**
 * Rows arrive newest first. The backend stores `rolled_back` both for a release
 * someone rolled back and for one the next deploy simply replaced; the release
 * that went live after it tells the two apart.
 */
export function fromBuildDeployments(rows = []) {
    let next = null; // the release that went live after the current row
    return rows.map((d) => {
        const replaced = d.status === 'rolled_back'
            && Boolean(d.deploy_completed_at)
            && next?.deploy_trigger !== 'rollback';
        if (d.deploy_completed_at) next = d;
        return {
            id: d.id || d.version,
            type: 'build',
            status: replaced ? 'superseded' : d.status || 'success',
            version: d.version,
            commitSha: d.commit_hash,
            commitMessage: d.commit_message,
            branch: d.branch,
            trigger: d.deploy_trigger || 'manual',
            duration: d.duration,
            timestamp: d.created_at,
            logs: d.logs,
        };
    });
}

/** A deploy that worked: serving now, or served until a later one replaced it. */
export function isSuccessfulDeploy(deploy) {
    return ['success', 'live', 'superseded'].includes(deploy.status);
}
