import { useState } from 'react';
import {
    GitPullRequest, ExternalLink, RefreshCw, Trash2, RotateCcw, Copy,
} from 'lucide-react';
import api from '../../services/api';
import { useToast } from '../../contexts/useToast.js';
import { useAuth } from '../../contexts/useAuth.js';
import { useOperations } from '../../contexts/OperationsContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useClipboard } from '../../hooks/useClipboard';
import { useServerQuery } from '../../hooks/useServerQuery';
import { usePolling } from '../../hooks/usePolling';
import { formatDateTime } from '../../utils/intl';
import EmptyState from '../EmptyState';
import ErrorState from '../ErrorState';
import PreviewCreateForm from './PreviewCreateForm';
import { previewRows } from './previewStatus';
import { Pill, serviceStatusKind, statusKind, statusLabel } from '../ds';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import { useTranslation } from 'react-i18next';
import { toastError } from '@/utils/errorMessage';
import InfoTip from '@/components/InfoTip';

const DEFAULT_TEMPLATE = 'pr-{pr_number}.{app_domain}';

const PreviewPanel = ({ appId }) => {
    const { t } = useTranslation();
    const toast = useToast();
    const { confirm } = useConfirm();

    const { copy } = useClipboard();
    const { isAdmin } = useAuth();
    const { operations, openRun, refresh } = useOperations();
    const [requests, setRequests] = useState({});
    const [savedSettings, setSettings] = useState(null);
    const config = useServerQuery(['preview-settings', appId], () => api.getPreviewSettings(appId));
    const list = useServerQuery(['previews', appId, isAdmin], () => api.getPreviews(appId));
    const settings = savedSettings ?? config.data;
    const previews = previewRows(list.data?.previews || [], requests, isAdmin ? operations : []);
    const [saving, setSaving] = useState(false);
    const [syncing, setSyncing] = useState(false);
    const [busyId, setBusyId] = useState(null);
    const [creating, setCreating] = useState(false);
    const [draft, setTemplate] = useState(null);
    const template = draft ?? settings?.domain_template ?? DEFAULT_TEMPLATE;

    // Poll only the rows. Refreshes must leave a domain template being edited intact.
    usePolling(list.refetch, 5000, {
        enabled: !list.isError && previews.some(p => p.refresh),
        immediate: false,
    });

    function load() {
        // The queries surface failures inline. A failed refresh after a successful
        // mutation must not report that the mutation itself failed.
        return Promise.allSettled([list.refetch(), ...(config.isError ? [config.refetch()] : [])]);
    }

    function trackJob(pr, result, kind) {
        if (result?.job_id) {
            const request = { id: result.job_id, kind, submittedAt: Date.now() };
            setRequests(previous => ({ ...previous, [pr.pr_number]: request }));
            if (isAdmin) refresh();
        }
    }

    async function saveSettings(patch) {
        setSaving(true);
        try {
            const updated = await api.updatePreviewSettings(appId, patch);
            setSettings(updated);
            if ('domain_template' in patch) setTemplate(null);
            toast?.success?.(t('app.previewList.previewSettingsSaved', 'Preview settings saved'));
        } catch (err) {
            console.error('Failed to save preview settings:', err);
            toastError(toast, t('app.previewList.couldNotSaveSettings', "Couldn't save the settings."), err);
        } finally {
            setSaving(false);
        }
    }

    async function handleToggle(enabled) {
        await saveSettings({ enabled });
    }

    async function handleSaveTemplate() {
        await saveSettings({ domain_template: template || DEFAULT_TEMPLATE });
    }

    async function handleSync() {
        setSyncing(true);
        try {
            await api.syncPreviews(appId);
            toast?.success?.(t('app.previewList.reconciledPreviewsAgainstOpenPrs', 'Reconciled previews against open PRs'));
            await load();
        } catch (err) {
            toastError(toast, t('app.previewList.syncFailed', "Couldn't sync previews."), err);
        } finally {
            setSyncing(false);
        }
    }

    async function handleRedeploy(preview) {
        setBusyId(preview.id);
        try {
            const result = await api.redeployPreview(appId, preview.id);
            trackJob(preview, result, 'preview.create');
            if (result.status === 'unavailable' || result.status === 'failed') {
                toastError(toast, t('app.previewList.previewNotDeployed', 'The preview was not deployed. Review its status below.'));
            } else {
                toast?.success?.(t('app.previewList.redeployingPreviewForPr', 'Redeploying preview for PR #{{prnumber}}', { prnumber: preview.pr_number }));
            }
            await load();
        } catch (err) {
            toastError(toast, t('app.previewList.redeployFailed', "Couldn't redeploy the preview."), err);
        } finally {
            setBusyId(null);
        }
    }

    async function handleCreate(pr) {
        setCreating(true);
        try {
            const result = await api.createPreview(appId, pr);
            trackJob(pr, result, 'preview.create');
            toast?.success?.(t('app.previewList.queued', 'Preview deployment queued. Refresh for status; execution details are in Jobs.'));
            await load();
        } catch (err) {
            toastError(toast, t('app.previewList.createFailed', 'Could not queue the preview.'), err);
        } finally {
            setCreating(false);
        }
    }

    async function handleDestroy(preview) {
        const ok = await confirm({
            title: t('app.previewList.destroyPreview', 'Delete preview'),
            message: t('app.previewList.tearDownThePreviewEnvironmentFor', 'Tear down the preview environment for PR #{{prnumber}}? This removes its temporary domain and resources.', { prnumber: preview.pr_number }),
            confirmText: t('app.previewList.destroy', 'Delete'),
            variant: 'danger',
        });
        if (!ok) return;
        setBusyId(preview.id);
        try {
            const result = await api.destroyPreview(appId, preview.id);
            trackJob(preview, result, 'preview.destroy');
            toast?.success?.(result.status === 'queued'
                ? t('app.previewList.deletionQueued', 'Preview deletion queued. Refresh for status.')
                : t('app.previewList.previewForPrDestroyed', 'Preview for PR #{{prnumber}} deleted', { prnumber: preview.pr_number }));
            await load();
        } catch (err) {
            toastError(toast, t('app.previewList.destroyFailed', "Couldn't delete the preview."), err);
        } finally {
            setBusyId(null);
        }
    }

    if (config.isLoading || list.isLoading) {
        return <EmptyState loading loadingVariant="cards" title={t('app.previewList.loadingPreviews', 'Loading previews…')} />;
    }

    if (config.isError || (list.isError && !list.data)) {
        return <ErrorState title={t('app.previewList.couldNotLoadPrPreviews', "Couldn't load PR previews.")}
            error={config.error || list.error} onRetry={load} />;
    }

    const enabled = !!settings?.enabled;

    return (
        <div className="preview-list">
            {/* Enable / configure card */}
            <div className="preview-settings">
                <div className="preview-settings__header">
                    <div className="preview-settings__title">
                        <GitPullRequest size={18} />
                        <div>
                            <h3>{t('app.previewList.prPreviewEnvironments', 'PR preview environments')}</h3>
                            <p className="preview-settings__hint">
                                {t('app.previewList.genericSupportShort', 'Git-backed Dockerfile and buildpack apps.')} <InfoTip>{t('app.previewList.genericSupport', 'Generic previews support local Git-backed Dockerfile and container-buildpack apps with nginx. Compose, remote targets and host-command builds are not supported. Configure preview DNS to point at this server.')}</InfoTip>
                            </p>
                        </div>
                    </div>
                    <div className="preview-settings__toggle">
                        <Label htmlFor="preview-enabled">{enabled ? t('app.previewList.enabled', 'Enabled') : t('app.previewList.disabled', 'Disabled')}</Label>
                        <Switch
                            id="preview-enabled"
                            checked={enabled}
                            disabled={saving}
                            onCheckedChange={handleToggle}
                        />
                    </div>
                </div>

                {enabled && (
                    <div className="preview-settings__template">
                        <Label htmlFor="preview-template">{t('app.previewList.domainTemplate', 'Domain template')}</Label>
                        <div className="preview-settings__template-row">
                            <Input
                                id="preview-template"
                                value={template}
                                onChange={(e) => setTemplate(e.target.value)}
                                placeholder={DEFAULT_TEMPLATE}
                                spellCheck={false}
                            />
                            <Button
                                variant="outline"
                                onClick={handleSaveTemplate}
                                disabled={saving || template === settings?.domain_template}
                            >
                                {t('common.actions.save', 'Save')}
                            </Button>
                        </div>
                        <p className="preview-settings__hint">
                            {t('app.previewList.placeholders', 'Placeholders:')} <code>{'{pr_number}'}</code>, <code>{'{branch}'}</code>,{' '}
                            <code>{'{app_domain}'}</code>.
                        </p>
                    </div>
                )}
            </div>

            {enabled && <>
                <div className="preview-settings__toggle">
                    <Label htmlFor="preview-inherit">{t('app.previewList.inheritEnv', 'Inherit application environment (may grant access to production databases and services)')}</Label>
                    <Switch id="preview-inherit" checked={!!settings?.inherit_environment} disabled={saving}
                        onCheckedChange={inherit_environment => saveSettings({ inherit_environment })} />
                </div>
                <PreviewCreateForm onCreate={handleCreate} busy={creating} />
            </>}

            {/* Active previews */}
            <div className="preview-list__toolbar">
                <h4>{t('app.previewList.activePreviews', 'Active previews')}</h4>
                <Button variant="ghost" onClick={load} disabled={list.isFetching}>{t('app.previewList.refresh', 'Refresh status')}</Button>
                <Button variant="ghost" onClick={handleSync} disabled={syncing}>
                    <RefreshCw size={15} className={syncing ? 'spin' : undefined} />
                    {t('app.previewList.syncWithOpenPrs', 'Sync with open PRs')}
                </Button>
            </div>

            {list.isError && <ErrorState compact message={t('app.previewList.couldNotLoadPrPreviews', "Couldn't load PR previews.")} onRetry={load} />}
            {previews.length === 0 ? !list.isError && (
                <EmptyState
                    icon={GitPullRequest}
                    title={t('app.previewList.noActivePreviews', 'No active previews')}
                    description={
                        enabled
                            ? t('app.previewList.createOrWebhook', 'Deploy a pinned branch above, or connect a signed PR webhook to this application.')
                            : t('app.previewList.enablePrPreviewsAboveToStart', 'Enable PR previews above to start deploying preview environments.')
                    }
                />
            ) : (
                <ul className="preview-list__items">
                    {previews.map((p) => (
                        <li key={p.id} className="preview-item">
                            <div className="preview-item__main">
                                <div className="preview-item__title">
                                    <span className="preview-item__pr">{t('app.previewList.pr', 'PR #')}{p.pr_number}</span>
                                    <span className="preview-item__name">{p.pr_title || '(untitled)'}</span>
                                    <Pill kind={serviceStatusKind(p.status)}>{p.status}</Pill>
                                </div>
                                <div className="preview-item__meta">
                                    {p.branch && <span className="preview-item__branch mono">{p.branch}</span>}
                                    {p.commit_sha && (
                                        <Button variant="ghost" size="sm" className="preview-item__sha mono" onClick={() => copy(p.commit_sha)}
                                            aria-label={`${t('common.actions.copy', 'Copy')} ${t('app.previewList.commit', 'Full commit SHA')} ${p.commit_sha}`}
                                            title={p.commit_sha}>
                                            {p.short_sha || p.commit_sha.slice(0, 7)} <Copy size={12} />
                                        </Button>
                                    )}
                                    {p.url && p.status === 'running' && (
                                        <a
                                            className="preview-item__url"
                                            href={p.url}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                        >
                                            {p.domain}
                                        </a>
                                    )}
                                    {p.expiry && <span>{t('app.settingsTab.expires', 'Expires')} <time dateTime={p.expiry}>{formatDateTime(p.expiry)}</time></span>}
                                </div>
                                {isAdmin && p.job && (
                                    <div className="preview-item__meta">
                                        <span>{p.job.kind === 'preview.destroy'
                                            ? t('app.previewList.destroyPreview', 'Delete preview')
                                            : t('app.previewList.createPreview', 'Deploy preview')}</span>
                                        <Pill kind={statusKind(p.job.status)}>{statusLabel(p.job.status)}</Pill>
                                        <Button variant="ghost" size="sm" onClick={() => openRun('job', p.job.id)}>
                                            {t('app.diskReclaim.viewJob', 'View job')}
                                        </Button>
                                    </div>
                                )}
                                {p.status_reason && <p className="preview-settings__hint">{p.status_reason}</p>}
                                {isAdmin && p.job?.error && p.job.error !== p.status_reason && <p className="preview-settings__hint">{p.job.error}</p>}
                                {p.status === 'unavailable' && !p.status_reason && (
                                    <p className="preview-settings__hint">
                                        {t('app.previewList.noRuntime', 'No provisioned runtime is recorded for this preview. Its URL is unavailable.')}
                                    </p>
                                )}
                            </div>
                            <div className="preview-item__actions">
                                {p.url && p.status === 'running' && (
                                    <Button variant="ghost" size="sm" asChild>
                                        <a href={p.url} target="_blank" rel="noopener noreferrer">
                                            <ExternalLink size={15} />
                                            {t('common.actions.open', 'Open')}
                                        </a>
                                    </Button>
                                )}
                                <Button
                                    variant="ghost"
                                    size="sm"
                                    onClick={() => handleRedeploy(p)}
                                    disabled={busyId === p.id}
                                >
                                    <RotateCcw size={15} />
                                    {t('app.previewList.redeploy', 'Redeploy')}
                                </Button>
                                <Button
                                    variant="ghost"
                                    size="sm"
                                    onClick={() => handleDestroy(p)}
                                    disabled={busyId === p.id}
                                >
                                    <Trash2 size={15} />
                                    {t('app.previewList.destroy', 'Delete')}
                                </Button>
                            </div>
                        </li>
                    ))}
                </ul>
            )}
        </div>
    );
};

export default function PreviewList({ appId }) {
    return <PreviewPanel key={appId} appId={appId} />;
}
