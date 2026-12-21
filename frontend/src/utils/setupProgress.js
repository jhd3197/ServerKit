// Store only onboarding choices and resource references. Status always comes
// from the panel, including when the operator resumes on a later visit.
export function setupProgressKey(userId, workspace) {
    return userId ? `serverkit.setup.v1.${userId}.${workspace ?? 'default'}` : null;
}

export function readSetupProgress(key) {
    try {
        const entry = key && JSON.parse(localStorage.getItem(key));
        return Array.isArray(entry?.failed) && entry.failed.every(item => typeof item === 'string')
            ? entry : null;
    } catch { return null; }
}

export function saveSetupProgress(key, value) {
    if (!key) return;
    try {
        if (value) localStorage.setItem(key, JSON.stringify(value));
        else localStorage.removeItem(key);
    } catch { /* Setup can still finish in a storage-restricted browser. */ }
}

export function rememberFirstService(key, result) {
    const entry = readSetupProgress(key);
    if (!entry || entry.appId || entry.jobId) return;
    const appId = result.app?.id ?? result.app_id;
    const jobId = result.deploy_job_id ?? result.job_id;
    if (appId || jobId) saveSetupProgress(key, { ...entry, appId, jobId });
}

export function matchingChecks(domains, monitors, now = Date.now()) {
    // Match exact host names. A paused, unprobed or stale monitor cannot prove
    // that the newly deployed service is reachable.
    const hosts = new Set(domains.map(domain => domain.name.toLowerCase()));
    return monitors.filter(monitor => {
        if (monitor.is_paused || !['http', 'keyword'].includes(monitor.check_type)) return false;
        const stamp = monitor.last_check_at;
        if (!stamp) return false;
        const time = Date.parse(/Z|[+-]\d\d:\d\d$/.test(stamp) ? stamp : `${stamp}Z`);
        if (!Number.isFinite(time) || time > now || now - time > 2000 * (monitor.check_interval || 60)) return false;
        try {
            const url = new URL(monitor.check_target);
            return ['https:', 'http:'].includes(url.protocol) && hosts.has(url.hostname);
        } catch { return false; }
    });
}

export async function loadSetupChecks(api, entry) {
    const job = entry.jobId
        ? (await api.getDeploymentJob(entry.jobId, false)).job : null;
    const appId = entry.appId || job?.app_id;
    if (!appId) return { job };
    const related = await api.getAppRelatedResources(appId);
    const domains = related.domains || [];
    const [monitorData, backup] = await Promise.all([
        domains.length ? api.getMonitors() : null,
        related.backup ? api.getBackupPolicy('application', appId) : null,
    ]);
    const checks = matchingChecks(domains, monitorData?.monitors || []);
    return {
        job, appId,
        https: domains.length ? domains.every(domain => domain.ssl_enabled) : null,
        up: checks.length ? checks.every(monitor => monitor.status === 'operational') : null,
        drill: backup?.restore_proof?.badge,
    };
}
