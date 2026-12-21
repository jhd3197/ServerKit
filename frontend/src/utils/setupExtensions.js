// A retry may follow a partially successful install or a failed final save.
// Preserve completed installs and try only the remaining selections.
export async function installSetupExtensions({ api, recommendations, checked, posture, previous, setStatus }) {
    const selected = new Map(
        recommendations.filter(rec => checked.has(rec.slug)).map(rec => [rec.slug, rec]),
    );
    for (const rec of posture) selected.set(rec.slug, rec);
    const installed = new Set(Object.keys(previous).filter(slug => previous[slug] === 'done'));
    const failed = [];
    for (const [slug, rec] of selected) {
        if (rec.installed || installed.has(slug)) {
            installed.add(slug);
            continue;
        }
        setStatus(slug, 'installing');
        try {
            if (rec.source === 'registry') await api.installRegistryExtension(slug);
            else await api.installBuiltinExtension(slug);
            installed.add(slug);
            setStatus(slug, 'done');
        } catch {
            setStatus(slug, 'error');
            failed.push(rec.display_name || slug);
        }
    }
    return { installed: [...installed], failed, postureReady: posture.every(rec => installed.has(rec.slug)) };
}
