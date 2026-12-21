// GET /servers returns a bare array. Keep support for wrapped responses too.
export function serverTargets(payload) {
    const rows = Array.isArray(payload) ? payload : payload?.servers;
    if (!Array.isArray(rows)) throw new TypeError('Invalid server list');
    return rows;
}

export function isConnectedTarget(server) {
    // The persisted status can still say online after a panel restart.
    return Boolean(server?.id) && server.status === 'online' && server.is_connected !== false;
}

export function confirmsConnection(server, targetId) {
    return Boolean(targetId && server?.id === targetId && server.is_connected === true
        && isConnectedTarget(server));
}

export function recipeTargetBlocker(server, recipe) {
    if (!isConnectedTarget(server)) return 'offline';
    if (server.management_mode === 'observed') return 'observed';
    const level = server.permission_level_effective || server.permission_level || 'full';
    if (level !== 'full' && recipe?.capabilities?.some(cap => String(cap).startsWith('apply:'))) {
        return level;
    }
    return null;
}
