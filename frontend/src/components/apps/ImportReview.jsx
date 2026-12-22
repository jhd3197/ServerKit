import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, ArrowLeft, ArrowRight, Clock, Database, Globe } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { FormField } from '@/components/FormField';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import ErrorState from '@/components/ErrorState';
import Spinner from '@/components/Spinner';
import api from '@/services/api';
import { formatBytes } from '@/utils/formatBytes';
import { importReview, matchesImportPlan } from '@/utils/importReview';

export function ImportWarnings({ warnings }) {
    const { t } = useTranslation();
    if (!warnings?.length) return null;
    return (
        <div className="import-wizard__callout import-wizard__callout--warning">
            <AlertTriangle size={16} aria-hidden="true" />
            <div>
                <strong>{t('app.importWizard.warnings', 'Warnings:')}</strong>
                <ul>{[...new Set(warnings)].map(message => <li key={message}>{message}</li>)}</ul>
            </div>
        </div>
    );
}

export function ImportPlan({ plan }) {
    const { t } = useTranslation();
    if (!plan) return null;
    return (
        <ul className="import-wizard__plan">
            <li>
                <Globe size={15} aria-hidden="true" />
                <div>
                    <strong>{plan.domain}</strong> · <code>{plan.docroot}</code>
                    {plan.php_version && <span> · {t('app.services.adopt.kindPhp', 'PHP')} {plan.php_version}</span>}
                    {plan.aliases?.length > 0 && <p>{t('app.importWizard.sharedRoot', 'Same folder')} · {plan.aliases.join(', ')}</p>}
                    {plan.skipped_domains?.length > 0 && <p>{t('app.importWizard.skippedDomains', 'Skipped domains')} · {plan.skipped_domains.join(', ')}</p>}
                </div>
            </li>
            <li>
                <Database size={15} aria-hidden="true" />
                <div>
                    <strong>{t('common.labels.databases', 'Databases')}</strong> · {plan.databases?.join(', ') || '—'}
                    {plan.skipped_databases?.length > 0 && <p>{t('app.importWizard.skippedDatabases', 'Skipped databases')} · {plan.skipped_databases.join(', ')}</p>}
                </div>
            </li>
            <li>
                <Clock size={15} aria-hidden="true" />
                <span>{t('app.cronJobs.cronJobs', 'Cron jobs')} · {plan.cron_count}</span>
            </li>
        </ul>
    );
}

export default function ImportReview({ record, draft, onChange, onBack, onRun, busy }) {
    const { t } = useTranslation();
    const { analysis, id } = record;
    const { sites, site, databases, options, ready } = useMemo(
        () => importReview(analysis, draft ?? record.options),
        [analysis, draft, record.options],
    );
    const [response, setResponse] = useState(null);
    const [retry, setRetry] = useState(0);

    // A response belongs to one selection only. Disable Run immediately when
    // an option changes, even before the new request's effect has started.
    useEffect(() => {
        if (!ready) return;
        let current = true;
        api.planImport(id, options).then(({ plan }) => {
            if (!current) return;
            if (!matchesImportPlan(plan, options)) {
                throw new Error(t('app.importWizard.planMismatch', 'The plan differs from your selection. Return to the report and review the site again.'));
            }
            setResponse({ options, plan });
        }).catch(error => {
            if (current) setResponse({ options, error });
        });
        return () => { current = false; };
    }, [id, options, ready, retry, t]);
    const { plan, error } = response?.options === options ? response : {};

    return (
        <div className="import-wizard__panel">
            <h2>{t('app.importWizard.reviewImport', 'Review import')}</h2>
            <p className="import-wizard__intro">
                {t('app.importWizard.singleService', 'Import one site into a stopped service. You choose when to publish it. Mailboxes and DNS records stay with the current provider.')}
            </p>
            <div className="import-wizard__options">
                {!sites.length ? (
                    <ErrorState compact message={t('app.importWizard.missingRoot', 'No site folder was found. Check the archive and run the analysis again.')} />
                ) : (sites.length > 1 || !site) && (
                    <FormField htmlFor="import-site" label={t('app.importWizard.chooseSite', 'Choose a site')} required>
                        <Select value={options.domain} onValueChange={domain => onChange({ domain })} disabled={busy}>
                            <SelectTrigger id="import-site">
                                <SelectValue placeholder={t('app.importWizard.chooseSite', 'Choose a site')} />
                            </SelectTrigger>
                            <SelectContent>
                                {sites.map(item => (
                                    <SelectItem key={item.domain} value={item.domain}>{item.domain} · {item.docroot || '—'}</SelectItem>
                                ))}
                            </SelectContent>
                        </Select>
                    </FormField>
                )}
                {site && databases.length > 0 && (
                    <fieldset className="import-wizard__databases" disabled={busy}>
                        <legend>{t('common.labels.databases', 'Databases')}</legend>
                        {databases.map(db => (
                            <label className="checkbox-label" key={db.name}>
                                <input
                                    type="checkbox"
                                    checked={options.databases.includes(db.name)}
                                    onChange={e => onChange({
                                        ...options,
                                        skip_db: false,
                                        databases: e.target.checked
                                            ? [...options.databases, db.name]
                                            : options.databases.filter(name => name !== db.name),
                                    })}
                                />
                                {db.name} · {formatBytes(db.size)}
                            </label>
                        ))}
                        <label className="checkbox-label">
                            <input type="checkbox" checked={options.skip_db} onChange={e => onChange({ ...options, skip_db: e.target.checked, databases: [] })} />
                            {t('app.importWizard.skipDatabaseImport', 'Skip database import')}
                        </label>
                        {!ready && <p role="status">{t('app.importWizard.chooseDatabases', 'Select the databases for this site or skip database import.')}</p>}
                    </fieldset>
                )}
                {site && analysis.crontab?.length > 0 && (sites.length > 1 ? (
                    <p>{t('app.importWizard.sharedCron', 'This backup contains several sites. Account-wide cron jobs will be skipped.')}</p>
                ) : (
                    <label className="checkbox-label">
                        <input type="checkbox" disabled={busy} checked={!options.skip_crontab} onChange={e => onChange({ ...options, skip_crontab: !e.target.checked })} />
                        {t('app.importWizard.includeCron', 'Install the cron jobs listed in the analysis')}
                    </label>
                ))}
            </div>
            <div aria-live="polite">
                {ready && !plan && !error && (
                    <div className="import-wizard__waiting">
                        <Spinner size="sm" /> {t('app.importWizard.checkingPlan', 'Checking the import plan…')}
                    </div>
                )}
                {error && <ErrorState compact error={error} onRetry={() => { setResponse(null); setRetry(n => n + 1); }} />}
                <ImportPlan plan={plan} />
                <ImportWarnings warnings={[...(analysis.unsupported ?? []), ...(plan?.warnings ?? [])]} />
            </div>
            <div className="import-wizard__actions">
                <Button variant="outline" onClick={onBack} disabled={busy}>
                    <ArrowLeft size={14} /> {t('app.importWizard.backToReport', 'Back to report')}
                </Button>
                <Button onClick={() => onRun(options)} disabled={busy || !ready || !plan}>
                    {busy ? <><Spinner size="sm" /> {t('app.importWizard.starting', 'Starting…')}</> : <>{t('app.importWizard.runImport', 'Run import')} <ArrowRight size={14} /></>}
                </Button>
            </div>
        </div>
    );
}
