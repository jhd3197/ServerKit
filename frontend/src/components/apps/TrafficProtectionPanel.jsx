import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Shield } from 'lucide-react';
import api from '@/services/api';
import { FormField } from '@/components/FormField';
import SegControl from '@/components/ds/SegControl';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { useToast } from '@/contexts/useToast';
import usePolling from '@/hooks/usePolling';
import { useConfirm } from '@/hooks/useConfirm';
import { toastError } from '@/utils/errorMessage';
import { downloadBlob } from '@/utils/downloadBlob';
import { formatDateTime } from '@/utils/intl';

const PROFILE_KIND = 'serverkit-traffic';
const LIMIT_KEYS = ['rate', 'burst', 'concurrency'];

function TrafficReadout({ metrics, modes }) {
    const { t } = useTranslation();
    const [selection, setSelection] = useState('current');
    const windows = metrics?.policy_windows;
    const choices = [
        { value: 'current', label: t('app.traffic.currentPolicy', 'Current') },
        ...(windows?.[1] ? [{ value: 'previous', label: t('app.traffic.previousPolicy', 'Previous') }] : []),
        { value: 'all', label: t('app.traffic.allPolicies', 'All policies') },
    ];
    const selected = choices.some(({ value }) => value === selection) ? selection : 'current';
    const interval = windows && selected !== 'all' ? windows[selected === 'previous' ? 1 : 0] : null;
    const pending = windows?.length === 0 && selected === 'current';
    const sample = interval || metrics;
    const summary = sample?.summary;
    const groups = summary?.protection?.groups;
    const eligible = groups?.public;
    const excluded = groups?.excluded;
    const complete = sample?.coverage?.state === 'complete';
    const values = [
        [t('app.traffic.successTotal', 'All 2xx'), summary?.status_2xx],
        [t('app.traffic.errorsTotal', 'All 5xx'), summary?.status_5xx],
        [t('app.traffic.eligible', 'Eligible requests'), eligible?.observed],
        [t('app.traffic.passed', 'Passed'), eligible?.passed],
        [t('app.traffic.wouldReject', 'Would reject'), eligible?.would_reject],
        [t('app.traffic.rejected', 'Rejected'), eligible?.rejected],
        [t('app.traffic.success', 'Eligible 2xx'), eligible?.success_2xx],
        [t('app.traffic.excluded', 'Excluded requests'), excluded?.observed],
        [t('app.traffic.excludedOk', 'Excluded 2xx'), excluded?.success_2xx],
        [t('app.traffic.excludedErrors', 'Excluded 5xx'), excluded?.status_5xx],
        [t('app.traffic.upstream', 'Upstream p95 (ms)'), summary?.upstream_p95_ms],
    ];
    return (
        <div className="app-panel-body">
            {windows && <SegControl options={choices} value={selected} onChange={setSelection}
                aria-label={t('app.traffic.comparison', 'Compare traffic policies')} />}
            <p className="app-panel-hint">
                {pending ? t('app.traffic.waiting', 'Waiting for a full minute after the policy change.') : interval
                    ? t('app.traffic.interval', '{{mode}} · {{minutes}} min · {{from}} to {{until}} · {{revision}}', {
                        mode: modes.find(({ value }) => value === interval.mode)?.label,
                        minutes: interval.minutes, from: formatDateTime(interval.from), until: formatDateTime(interval.until),
                        revision: interval.revision?.slice(0, 8),
                    }) : t('app.traffic.window', 'Last hour across all policies on this service. Results refresh every minute.')}
            </p>
            {!pending && !complete && (
                <p role="status" className="alert alert-warning">
                    {t('app.traffic.coverage', 'Coverage is incomplete or unknown. Missing samples can hide rejected requests and errors.')}
                </p>
            )}
            {!pending && <dl className="traffic-policy__grid">
                {values.map(([label, value]) => (
                    <div key={label}>
                        <dt>{label}</dt>
                        <dd>{!complete && !value ? '—' : value ?? '—'}</dd>
                    </div>
                ))}
            </dl>}
        </div>
    );
}

export default function TrafficProtectionPanel({ app, onChanged }) {
    const { t } = useTranslation();
    const toast = useToast();
    const { confirm } = useConfirm();
    const [site, setSite] = useState(null);
    const [draft, setDraft] = useState(null);
    const [preview, setPreview] = useState(null);
    const [metrics, setMetrics] = useState(null);
    const [busy, setBusy] = useState(false);
    const [failure, setFailure] = useState(null);
    const profileInput = useRef(null);

    useEffect(() => {
        let active = true;
        api.getTrafficProtection(app.id).then((data) => {
            if (!active) return;
            setSite(data);
            setDraft({ ...data.policy, mode: data.policy.mode === 'off' ? 'observe' : data.policy.mode });
        }).catch((err) => { if (active) setFailure(err.message); });
        return () => { active = false; };
    }, [app.id]);

    usePolling(async () => {
        setMetrics(await api.getAppRequestMetrics(app.id, '1h'));
    }, 60000, { enabled: Boolean(site?.available), onError: () => setMetrics(null) });

    function edit(key, value) {
        if (busy) return;
        setDraft((previous) => ({ ...previous, [key]: value }));
        setPreview(null);
    }

    function exportLimits() {
        const { rate, burst, concurrency } = site.policy;
        const profile = { kind: PROFILE_KIND, version: 1, rate, burst, concurrency };
        downloadBlob(JSON.stringify(profile, null, 2), 'serverkit-traffic-v1.json', { type: 'application/json' });
    }

    async function importLimits(event) {
        const file = event.target.files?.[0];
        event.target.value = '';
        if (!file || busy) return;
        setBusy(true);
        setPreview(null);
        try {
            const profile = file.size <= 4096 && JSON.parse(await file.text());
            if (profile?.kind !== PROFILE_KIND || profile.version !== 1 || Object.keys(profile).length !== 5
                || !LIMIT_KEYS.every((key) => {
                    const [min, max] = site.bounds[key];
                    return Number.isInteger(profile[key]) && profile[key] >= min && profile[key] <= max;
                })) throw new Error('Invalid profile');
            // Paths and authorization to enforce always belong to the target site.
            const { rate, burst, concurrency } = profile;
            setDraft((previous) => ({ ...previous, mode: 'observe', rate, burst, concurrency }));
            toast.success(t('app.traffic.loaded', 'Limits loaded for observation. Review this site’s paths before applying.'));
        } catch {
            toast.error(t('app.traffic.invalid', 'Choose a version 1 ServerKit traffic profile with valid limits.'));
        } finally {
            setBusy(false);
        }
    }

    async function review(event) {
        event.preventDefault();
        setBusy(true);
        setPreview(null);
        try {
            const change = await api.previewTrafficProtection(app.id, draft);
            setPreview(change);
        } catch (err) {
            toastError(toast, t('app.traffic.previewFailed', 'Could not preview traffic protection.'), err);
        } finally {
            setBusy(false);
        }
    }

    async function apply() {
        if (preview.policy.mode === 'enforce' && !await confirm({
            title: t('app.traffic.confirmTitle', 'Enforce these limits?'),
            message: t('app.traffic.confirm', 'Excess requests will receive HTTP 429 or 503. Check the observed impact and verify client IP forwarding if you use a CDN or another proxy.'),
            confirmText: t('app.traffic.enforce', 'Enforce'),
        })) return;
        setBusy(true);
        try {
            const { policy } = await api.applyTrafficProtection(app.id, preview);
            setSite({ ...site, policy });
            setMetrics({ policy_windows: [] });
            setDraft(policy);
            toast.success(t('app.traffic.applied', 'Traffic policy saved and nginx reloaded.'));
            onChanged?.();
        } catch (err) {
            toastError(toast, t('app.traffic.applyFailed', 'Could not apply the traffic policy.'), err);
        } finally {
            setPreview(null);
            setBusy(false);
        }
    }

    if (failure) return <p className="alert alert-danger" role="alert">{failure}</p>;
    if (!site || !draft) return <p>{t('common.loading', 'Loading…')}</p>;
    const modes = [
        { value: 'off', label: t('app.traffic.off', 'Off') },
        { value: 'observe', label: t('app.traffic.observe', 'Observe') },
        { value: 'enforce', label: t('app.traffic.enforce', 'Enforce') },
    ];
    const limits = [
        ['rate', t('app.traffic.rate', 'Requests per second per IP')],
        ['burst', t('app.traffic.burst', 'Extra requests per IP in a burst')],
        ['concurrency', t('app.traffic.concurrency', 'Concurrent requests across this site')],
    ];
    return (
        <section className="sk-detail-settings__section traffic-policy">
            <h3 className="sk-detail-settings__section-title">{t('app.settingsTab.traffic', 'Traffic protection')}</h3>
            <div className="app-panel">
                <div className="app-panel-header">
                    <Shield />
                    <span>{t('app.traffic.active', 'Active mode · {{mode}}', { mode: modes.find((item) => item.value === site.policy.mode)?.label })}</span>
                </div>
                {!site.available ? <p className="app-panel-body">{site.reason}</p> : (
                    <form className="app-panel-body" onSubmit={review}>
                        <p className="app-panel-hint">
                            {t('app.traffic.hint', 'Observe a public path before enforcing the same limits. Nginx records what it would reject during observation and leaves requests untouched.')}
                        </p>
                        <SegControl options={modes} value={draft.mode} onChange={(value) => edit('mode', value)}
                            aria-label={t('app.traffic.mode', 'Proposed mode')} />
                        {draft.mode !== 'off' && (
                            <>
                                <div className="traffic-policy__grid">
                                    <FormField label={t('app.traffic.prefix', 'Public path and subpaths')} required>
                                        <Input value={draft.prefix} maxLength={100} disabled={busy} required
                                            onChange={(event) => edit('prefix', event.target.value)} />
                                    </FormField>
                                    <FormField label={t('app.traffic.probe', 'Verification path (HEAD)')} required>
                                        <Input value={draft.probe_path} maxLength={100} disabled={busy} required
                                            onChange={(event) => edit('probe_path', event.target.value)} />
                                    </FormField>
                                    {limits.map(([key, label]) => (
                                        <FormField key={key} label={label} required>
                                            <Input type="number" min={site.bounds[key][0]} max={site.bounds[key][1]}
                                                value={draft[key]} required disabled={busy}
                                                onChange={(event) => edit(key, event.target.value === '' ? '' : Number(event.target.value))} />
                                        </FormField>
                                    ))}
                                </div>
                                <p className="app-panel-hint">
                                    {t('app.traffic.exclusions', 'Only anonymous GET and HEAD requests qualify. Writes, cookies, authorization headers, query strings, upgrades, event streams and common checkout, admin, API and webhook paths bypass these limits. Choose a narrow public path for custom applications.')}
                                </p>
                                <p className="app-panel-hint">
                                    {t('app.traffic.verify', 'Choose a safe verification path that returns 2xx or 3xx. ServerKit checks it locally before and after reload and restores the previous configuration if the second check fails.')}
                                </p>
                            </>
                        )}
                        {preview && (preview.changed ? (
                            <details open>
                                <summary>{t('app.traffic.diff', 'Proposed nginx changes')}</summary>
                                <pre className="traffic-policy__diff">{preview.diff}</pre>
                            </details>
                        ) : <p role="status">{t('app.traffic.unchanged', 'This policy is already active.')}</p>)}
                        <div className="traffic-policy__actions">
                            <Button variant="outline" type="submit" disabled={busy}>{t('app.traffic.preview', 'Preview changes')}</Button>
                            {preview?.changed && (
                                <Button type="button" onClick={apply} disabled={busy}>
                                    {draft.mode === 'off' ? t('app.traffic.detach', 'Remove protection') : t('app.traffic.apply', 'Apply policy')}
                                </Button>
                            )}
                        </div>
                        <div className="traffic-policy__actions">
                            <input type="file" accept=".json,application/json" hidden ref={profileInput} onChange={importLimits} />
                            <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => profileInput.current.click()}>
                                {t('app.traffic.importLimits', 'Import limits')}
                            </Button>
                            {site.policy.mode !== 'off' && (
                                <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={exportLimits}>
                                    {t('app.traffic.exportLimits', 'Export active limits')}
                                </Button>
                            )}
                        </div>
                    </form>
                )}
            </div>
            {site.available && <div className="app-panel"><TrafficReadout
                key={`${app.id}-${site.policy.mode}`} metrics={metrics} modes={modes} /></div>}
        </section>
    );
}
