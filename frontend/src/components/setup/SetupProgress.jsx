import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Button } from '../ui/button';
import { Card, CardHeader } from '../ui/card';
import { Pill, statusKind } from '../ds';
import ErrorState from '../ErrorState';
import { useSetupProgressKey } from '../../hooks/useSetupProgressKey';
import { useServerQuery } from '../../hooks/useServerQuery';
import { loadSetupChecks, readSetupProgress, saveSetupProgress } from '../../utils/setupProgress';
import api from '../../services/api';

export default function SetupProgress() {
    const progressKey = useSetupProgressKey();
    return <Checklist key={progressKey} progressKey={progressKey} />;
}

function Checklist({ progressKey }) {
    const { t } = useTranslation();
    const [entry, setEntry] = useState(() => readSetupProgress(progressKey));
    const started = !!(entry?.appId || entry?.jobId);
    const query = useServerQuery(
        ['setup-progress', progressKey, entry?.appId, entry?.jobId],
        () => loadSetupChecks(api, entry),
        { enabled: started, refetchInterval: 30_000 },
    );
    if (!entry) return null;
    const { job, appId, https, up, drill } = query.data || {};
    const unknown = t('app.monitorShared.unknown', 'Unknown');
    const failed = t('common.state.failed', 'Failed');
    const passed = t('app.protectionStatusCard.drillPassed', 'Passed');
    const jobState = job?.result?.readiness === 'degraded' ? 'degraded' : job?.status;
    const jobText = {
        pending: t('app.deployConsole.queued', 'Queued'),
        running: t('app.deployConsole.running', 'Running'),
        succeeded: t('app.deployConsole.succeeded', 'Succeeded'),
        failed,
        cancelled: t('app.deployConsole.cancelled', 'Cancelled'),
        degraded: t('app.monitorShared.degraded', 'Degraded'),
    }[jobState];
    const drillText = {
        ok: passed,
        stale: t('app.protectionStatusCard.drillOverdue', 'Overdue'),
        never: t('app.protectionStatusCard.drillNever', 'Never run'),
        skipped: t('app.protectionStatusCard.drillSkipped', 'Skipped for lack of space'),
        failed,
    }[drill];
    function dismiss() {
        saveSetupProgress(progressKey, null);
        setEntry(null);
    }
    return (
        <Card variant="legacy">
            <CardHeader variant="legacy">
                <h3>{job?.app_name || t('app.walkthroughs.createServiceTitle', 'Create your first service')}</h3>
                <Button variant="ghost" size="sm" onClick={dismiss}>{t('common.actions.dismiss', 'Dismiss')}</Button>
            </CardHeader>
            {entry.failed.length > 0 && (
                <p role="status" className="alert alert-warning">
                    {failed} · {entry.failed.join(', ')}
                    <Link to="/extensions">{t('common.labels.extensions', 'Extensions')}</Link>
                </p>
            )}
            {query.error && <ErrorState compact error={query.error} onRetry={() => query.refetch().catch(() => {})} />}
            <ul className="setup-checks">
                {!started && (
                    <li><Link to={entry.templates ? '/templates' : '/services/new'}>
                        {entry.templates ? t('app.routeManifest.templates', 'Templates') : t('app.walkthroughs.openWizard', 'Open wizard')}
                    </Link></li>
                )}
                {entry.jobId && (
                    <li>
                        <Link to={`/deployments/${entry.jobId}`}>{t('app.deploymentJobProgress.openConsole', 'Open console →')}</Link>
                        {!query.error && <Pill kind={statusKind(jobState)}>{query.isLoading ? t('common.loading', 'Loading…') : jobText || unknown}</Pill>}
                    </li>
                )}
                {appId && !query.error && (
                    <>
                        <li>
                            <Link to={`/services/${appId}/settings/domain`}>{t('app.settingsTab.domainSsl', 'Domain and SSL')}</Link>
                            <Pill kind={statusKind(https ? 'ok' : 'pending')}>{https ? t('app.setupStepSummary.enabled', 'Enabled') : t('app.walkthroughs.enableHttps', 'Enable HTTPS')}</Pill>
                        </li>
                        <li>
                            <Link to="/monitoring/monitors">{t('common.labels.monitoring', 'Monitoring')}</Link>
                            <Pill kind={statusKind(up == null ? 'unknown' : up ? 'ok' : 'failed')}>{up == null ? unknown : up ? passed : failed}</Pill>
                        </li>
                        <li>
                            <Link to={`/services/${appId}/settings/backups`}>{t('app.protectionStatusCard.lastDrill', 'Last restore drill')}</Link>
                            <Pill kind={statusKind(drill)}>{drillText || unknown}</Pill>
                        </li>
                    </>
                )}
            </ul>
        </Card>
    );
}
