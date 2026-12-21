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
        const submitted = requests[preview.pr_number];
        // A webhook can supersede an action from this tab. An explicit null
        // means no job is associated anymore, even if local history has one.
        const request = Object.hasOwn(preview, 'job') ? preview.job : submitted;
        const liveJob = request && operations.find(op => op.runKind === 'job'
            && op.kind === request.kind && String(op.id) === String(request.id));
        const job = liveJob || preview.job;
        // Non-admins don't receive job events. Allow time for the worker to
        // start, but don't poll a stable runtime indefinitely without a job.
        const recent = submitted && now - submitted.submittedAt < 60_000;
        return {
            ...preview,
            expiry: previewExpiry(preview.expires_at),
            job,
            refresh: preview.status === 'queued' || preview.status === 'building'
                || Boolean(recent || (job && !isTerminalRunStatus(job.status))),
        };
    });
}
