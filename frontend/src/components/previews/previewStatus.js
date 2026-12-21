import { isTerminalRunStatus } from '../../hooks/runStream.js';

// ApplicationPreview stores UTC timestamps and may serialize them without an offset.
export function previewExpiry(iso) {
    if (!iso) return null;
    const timestamp = /(?:Z|[+-]\d\d:\d\d)$/i.test(iso) ? iso : `${iso}Z`;
    return Number.isFinite(Date.parse(timestamp)) ? timestamp : null;
}

// An existing preview can still be serving its previous commit while its next
// deployment (or deletion) waits in Jobs. Keep those two statuses separate.
export function previewRows(previews, requests, operations, now = Date.now()) {
    return previews.map(preview => {
        const request = requests[preview.pr_number];
        const job = request && operations.find(op => op.runKind === 'job'
            && op.kind === request.kind && String(op.id) === String(request.id));
        // Non-admins don't receive job events. Allow time for the worker to
        // start, but don't poll a stable runtime indefinitely without a job.
        const recent = request && now - request.submittedAt < 60_000;
        return {
            ...preview,
            expiry: previewExpiry(preview.expires_at),
            job,
            refresh: preview.status === 'queued' || preview.status === 'building'
                || Boolean(recent || (job && !isTerminalRunStatus(job.status))),
        };
    });
}
