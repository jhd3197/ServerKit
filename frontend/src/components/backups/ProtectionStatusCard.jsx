import { Pill, MetricCard, KpiBand, statusKind, statusLabel } from '@/components/ds';
import { Switch } from '@/components/ui/switch';
import { Button } from '@/components/ui/button';
import { Archive, Clock, DollarSign, HardDrive, Play, ExternalLink, Loader2, FlaskConical } from 'lucide-react';
import { humanSize, formatMoney, formatWhen, formatDateTime } from './format';
import { useTranslation } from 'react-i18next';

// Card 1 of the backup "Protection" panel: a presentational status summary.
// Derives a single status (Protected / Pending / Failed / Running / Off) from
// the policy snapshot, then renders the toggle, status line, KPIs, and actions.
// All data is pre-shaped by the parent (policyView); this component holds no
// state and triggers behavior purely through the supplied callbacks.

// Pill colour + label come from the ONE shared status vocabulary (ds/status).

// Pick the status key from the policy snapshot. Failure wins over everything so
// a broken last run is never hidden behind an "enabled" badge.
function resolveStatus(policy, isRunning) {
    if (policy.last_status === 'failed') return 'failed';
    if (policy.last_status === 'degraded') return 'degraded';
    if (policy.enabled && (policy.last_status === 'running' || isRunning)) return 'running';
    if (!policy.enabled) return 'off';
    if (policy.last_status === 'success') return 'protected';
    // Enabled but no definitive status yet (e.g. queued first run).
    return 'pending';
}

const ProtectionStatusCard = ({
    policyView,
    onToggle,
    onBackupNow,
    onRunDrill,
    onViewGlobal,
    onViewJobs,
    busy,
    backingUp,
    drilling,
}) => {
    const { t } = useTranslation();
    if (!policyView) {
        return (
            <div className="app-panel protection-status-card">
                <div className="app-panel-header">
                    <Archive size={16} />
                    <span>{t('app.protectionStatusCard.protection', 'Protection')}</span>
                </div>
                <div className="app-panel-body" />
            </div>
        );
    }

    const policy = policyView.policy || {};
    const enabled = !!policy.enabled;
    const isRunning = !!policyView.is_running;
    const nextRunAt = policyView.next_run_at;
    const proof = policyView.restore_proof;
    const proofLabel = {
        ok: t('app.protectionStatusCard.drillPassed', 'Passed'),
        failed: t('app.protectionStatusCard.drillFailed', 'Failed'),
        stale: t('app.protectionStatusCard.drillOverdue', 'Overdue'),
        skipped: t('app.protectionStatusCard.drillSkipped', 'Skipped for lack of space'),
        never: t('app.protectionStatusCard.drillNever', 'Never run'),
    }[proof?.badge] || t('app.protectionStatusCard.drillUnknown', 'Unknown');

    const statusKey = resolveStatus(policy, isRunning);
    const statusPill = <Pill kind={statusKind(statusKey)}>{statusLabel(statusKey)}</Pill>;

    const subtitle = enabled
        ? 'Backups run on the configured schedule.'
        : 'Turn on to back up this site automatically.';

    // Inline status line (and, for the failed state, a deep-link to Jobs).
    let statusLine = null;
    let statusAction = null;
    if (statusKey === 'failed' || statusKey === 'degraded') {
        statusLine = statusKey === 'degraded'
            ? t('app.protectionStatusCard.remoteFailed', 'Local backup saved. The remote copy could not be confirmed.')
            : `Last backup failed at ${formatWhen(policy.last_run_at)}`;
        statusAction = (
            <Button variant="ghost" size="sm" onClick={onViewJobs}>
                {t('app.protectionStatusCard.viewInJobs', 'View in Jobs')}
            </Button>
        );
    } else if (statusKey === 'running') {
        statusLine = 'A backup is in progress…';
    } else if (statusKey === 'protected') {
        const cost = formatMoney((policy.last_cost_local || 0) + (policy.last_cost_remote || 0));
        statusLine = `Last backup: ${formatWhen(policy.last_run_at)} · ${humanSize(policy.last_size)} · ${cost}`;
    } else if (statusKey === 'pending') {
        statusLine = nextRunAt
            ? `First backup will run at ${formatDateTime(nextRunAt)}`
            : 'First backup will run soon';
    } else {
        statusLine = 'Backups are not running automatically';
    }

    const nextBackupValue = enabled && nextRunAt ? formatDateTime(nextRunAt) : '—';

    return (
        <div className="app-panel protection-status-card">
            <div className="app-panel-header">
                <Archive size={16} />
                <span>{t('app.protectionStatusCard.protection', 'Protection')}</span>
                <span className="app-panel-header-actions">{statusPill}</span>
            </div>
            <div className="app-panel-body">
                <div className="protection-status-card__toggle">
                    <Switch
                        id="auto-backups"
                        checked={enabled}
                        onCheckedChange={onToggle}
                        disabled={busy}
                    />
                    <label htmlFor="auto-backups">
                        <span className="protection-status-card__toggle-title">{t('app.protectionStatusCard.automaticBackups', 'Automatic backups')}</span>
                        <span className="protection-status-card__toggle-sub">{subtitle}</span>
                    </label>
                </div>

                <div className="protection-status-card__status">
                    {statusPill}
                    <span>{statusLine}</span>
                    {statusAction}
                </div>

                {proof && (
                    <div className="protection-status-card__status">
                        <span>{t('app.protectionStatusCard.lastDrill', 'Last restore drill')}</span>
                        <Pill kind={statusKind(proof.badge === 'stale' ? 'degraded' : proof.badge)}>{proofLabel}</Pill>
                        {policy.last_drill_at && <span>{formatWhen(policy.last_drill_at)}</span>}
                    </div>
                )}

                <KpiBand>
                    <MetricCard
                        tone="accent"
                        icon={<Clock size={16} />}
                        value={nextBackupValue}
                        label={t('app.protectionStatusCard.nextBackup', 'Next backup')}
                    />
                    <MetricCard
                        tone="green"
                        icon={<DollarSign size={16} />}
                        value={policyView.monthly_cost_display}
                        label={t('app.protectionStatusCard.monthlyCost', 'Monthly cost')}
                    />
                    <MetricCard
                        tone="cyan"
                        icon={<HardDrive size={16} />}
                        value={policyView.storage_used_human}
                        label={t('app.protectionStatusCard.storageUsed', 'Storage used')}
                    />
                </KpiBand>

                <div className="protection-status-card__actions">
                    <Button variant="primary" size="sm" onClick={onBackupNow} disabled={backingUp}>
                        {backingUp ? <Loader2 size={14} className="spin" /> : <Play size={14} />}
                        {t('app.protectionStatusCard.backUpNow', 'Back up now')}
                    </Button>
                    {proof && onRunDrill && (
                        <Button variant="ghost" size="sm" onClick={onRunDrill} disabled={drilling || !proof.can_drill}>
                            {drilling ? <Loader2 size={14} className="spin" /> : <FlaskConical size={14} />}
                            {t('app.protectionStatusCard.runDrill', 'Run drill now')}
                        </Button>
                    )}
                    <Button variant="ghost" size="sm" onClick={onViewGlobal}>
                        <ExternalLink size={14} />
                        {t('app.protectionStatusCard.viewInGlobalBackups', 'View in global backups')}
                    </Button>
                </div>
            </div>
        </div>
    );
};

export default ProtectionStatusCard;
