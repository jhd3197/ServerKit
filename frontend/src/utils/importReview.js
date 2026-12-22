// Older analyses list every hostname. A document root shared by aliases is
// still a single site. Prefer the server's grouping when it is available.
export function importSites(analysis) {
    if (Array.isArray(analysis.sites)) return analysis.sites;
    const roots = new Map();
    for (const row of analysis.domains ?? []) {
        if (!row.domain || !row.docroot) continue;
        const key = row.docroot.replace(/\/+$/, '');
        const site = roots.get(key);
        if (!site) {
            roots.set(key, { ...row, aliases: [] });
        } else if (site.domain !== row.domain && !site.aliases.includes(row.domain)) {
            site.aliases.push(row.domain);
        }
    }
    return [...roots.values()];
}

// Never carry database selections from one root to another. Re-check saved
// choices against the current inventory before requesting a fresh plan.
export function importReview(analysis, saved) {
    const choice = saved ?? {};
    const sites = importSites(analysis);
    const databases = (analysis.databases ?? []).filter(db => db.engine === 'mysql');
    const multiple = sites.length > 1;
    const site = sites.find(s => s.domain === choice.domain)
        ?? (!multiple && !choice.domain ? sites[0] : undefined);
    const skipDb = databases.length === 0 || Boolean(site && choice.skip_db);
    const names = databases.map(db => db.name);
    const selected = Array.isArray(choice.databases) ? choice.databases : (multiple ? [] : names);
    const options = {
        domain: site?.domain ?? '',
        databases: site && !skipDb ? names.filter(name => selected.includes(name)) : [],
        skip_db: skipDb,
        skip_crontab: !site || multiple || !analysis.crontab?.length || choice.skip_crontab !== false,
    };
    const ready = Boolean(site && (skipDb || options.databases.length));
    return { sites, site, databases, options, ready };
}

export function matchesImportPlan(plan, options) {
    return plan?.domain === options.domain && Boolean(plan.docroot)
        && Array.isArray(plan.databases)
        && plan.databases.length === options.databases.length
        && options.databases.every(name => plan.databases.includes(name))
        && (!options.skip_crontab || plan.cron_count === 0);
}

// The server owns a run's saved options, including on a retry after reload.
export function importStep(record, review = false) {
    if (record.status === 'analyzed' && review) return 4;
    if (record.status === 'failed') {
        return !record.analysis || record.current_step === 'analyze' ? 3 : 5;
    }
    return ['running', 'completed'].includes(record.status) ? 5 : 3;
}
