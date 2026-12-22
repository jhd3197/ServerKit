import { formatBytes } from '@/utils/formatBytes';
import { useState, useEffect, useCallback, useRef } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
    ArrowDownToLine, ArrowLeft, ArrowRight, CheckCircle2, ChevronRight, Clock,
    Database, Globe, Link2, Package, RotateCcw, Trash2, AlertTriangle,
    Upload, Users,
} from 'lucide-react';
import { SiCpanel, SiPlesk, SiWordpress } from 'react-icons/si';
import InfoTip from '../components/InfoTip';
import api from '../services/api';
import HtaccessConverter from '../components/apps/HtaccessConverter';
import ImportReview, { ImportPlan, ImportWarnings } from '../components/apps/ImportReview';
import { importReview, importStep } from '@/utils/importReview';
import { useToast } from '../contexts/useToast.js';
import { useConfirm } from '../hooks/useConfirm';
import { DataTable, Pill, statusKind } from '@/components/ds';
import PageLayout from '../layouts/PageLayout';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import Spinner from '../components/Spinner';
import ErrorState from '../components/ErrorState';
import { usePolling } from '@/hooks/usePolling';
import { useTranslation } from 'react-i18next';
import { errorReason } from '@/utils/errorMessage';
import { formatDateTime } from '@/utils/intl';

const POLL_MS = 2000;

const SOURCE_TYPES = [
    {
        id: 'cpanel', Logo: SiCpanel, format: 'cpmove .tar.gz',
        name: 'cPanel full backup',
        descriptionKey: 'app.importWizard.aCpmoveBackupTarGzArchive', description: 'A cpmove / backup-*.tar.gz archive from cPanel\'s Full Account Backup.',
    },
    {
        id: 'plesk', Logo: SiPlesk, format: '.tar / .tgz / .tar.gz / .zip',
        name: 'Plesk',
        descriptionKey: 'app.importWizard.pleskArchive', description: 'A complete backup of one Plesk Linux subscription, including website files and database dumps.',
    },
    {
        id: 'directadmin', format: 'backup .tar.gz',
        name: 'DirectAdmin',
        descriptionKey: 'app.importWizard.aUserBackupArchiveCreatedBy', description: 'A user backup archive created by DirectAdmin\'s Create/Restore Backups.',
    },
    {
        id: 'hestia', format: 'v-backup .tar',
        name: 'Hestia',
        descriptionKey: 'app.importWizard.aVBackupUserArchiveFrom', description: 'A v-backup-user archive from HestiaCP (also fits VestaCP layouts).',
    },
];

// Import status -> Pill colour comes from the ONE shared vocabulary
// (ds/status), shared by the run pane and the history list.
function StatusPill({ status }) {
    return <Pill kind={statusKind(status)}>{status}</Pill>;
}

// Analysis report (step 3): domains/databases tables, db users, crontab,
// warnings + unsupported callouts. Pure render off the contract's shape.
// Analysis report tables: what the archive holds, read-only.
const DOMAIN_COLUMNS = [
    {
        key: 'domain',
        headerKey: 'common.labels.domain', header: 'Domain',
        cellClassName: 'sk-cell-mono',
        render: (d) => d.domain,
    },
    {
        key: 'type',
        headerKey: 'common.labels.type', header: 'Type',
        cellClassName: 'sk-cell-dim',
        render: (d) => d.type || '—',
    },
    {
        key: 'docroot',
        headerKey: 'app.importWizard.docroot', header: 'Docroot',
        cellClassName: 'sk-cell-mono',
        render: (d) => d.docroot || '—',
    },
];

const DATABASE_COLUMNS = [
    {
        key: 'name',
        headerKey: 'common.labels.name', header: 'Name',
        render: (db) => db.name,
    },
    {
        key: 'engine',
        headerKey: 'app.importWizard.engine', header: 'Engine',
        cellClassName: 'sk-cell-dim',
        render: (db) => db.engine || '—',
    },
    {
        key: 'size',
        headerKey: 'common.labels.size', header: 'Size',
        cellClassName: 'sk-cell-dim',
        render: (db) => formatBytes(db.size),
    },
    {
        key: 'dump_path',
        headerKey: 'app.importWizard.dump', header: 'Dump',
        cellClassName: 'sk-cell-mono',
        render: (db) => db.dump_path || '—',
    },
];

function AnalysisReport({ analysis }) {
    const { t } = useTranslation();
    const domains = analysis.domains || [];
    const databases = analysis.databases || [];
    const dbUsers = analysis.db_users || [];
    const crontab = analysis.crontab || [];
    const warnings = analysis.warnings || [];
    const unsupported = analysis.unsupported || [];

    return (
        <div className="import-wizard__report">
            <div className="import-wizard__report-meta">
                <span>{t('app.importWizard.format', 'Format')} <code>{analysis.format || '—'}</code></span>
                <span>PHP <code>{analysis.php_version || '—'}</code></span>
                <span>{t('app.importWizard.mailAccounts', 'Mail accounts')} <code>{analysis.mail_accounts_count ?? 0}</code></span>
            </div>

            {unsupported.length > 0 && (
                <div className="import-wizard__callout import-wizard__callout--danger">
                    <AlertTriangle size={16} aria-hidden="true" />
                    <div>
                        <strong>{t('app.importWizard.notSupportedTheseItemsWillBe', 'Not supported. These items will be skipped:')}</strong>
                        <ul>{unsupported.map((u, i) => <li key={i}>{u}</li>)}</ul>
                    </div>
                </div>
            )}
            <ImportWarnings warnings={warnings} />

            <section className="import-wizard__report-section">
                <h3><Globe size={15} aria-hidden="true" /> {t('app.importWizard.domains', 'Domains (')}{domains.length})</h3>
                {domains.length === 0 ? (
                    <p className="import-wizard__muted">{t('app.importWizard.noDomainsFoundInTheArchive', 'No domains found in the archive.')}</p>
                ) : (
                    <DataTable
                        columns={DOMAIN_COLUMNS}
                        data={domains}
                        keyField="domain"
                        sortable={false}
                        columnMenu={false}
                    />
                )}
            </section>

            <section className="import-wizard__report-section">
                <h3><Database size={15} aria-hidden="true" /> {t('app.importWizard.databases', 'Databases (')}{databases.length})</h3>
                {databases.length === 0 ? (
                    <p className="import-wizard__muted">{t('app.importWizard.noDatabaseDumpsFound', 'No database dumps found.')}</p>
                ) : (
                    <DataTable
                        columns={DATABASE_COLUMNS}
                        data={databases}
                        keyField="name"
                        sortable={false}
                        columnMenu={false}
                    />
                )}
            </section>

            {dbUsers.length > 0 && (
                <section className="import-wizard__report-section">
                    <h3><Users size={15} aria-hidden="true" /> {t('app.importWizard.databaseUsers', 'Database users (')}{dbUsers.length})</h3>
                    <div className="import-wizard__chips">
                        {dbUsers.map((u) => (
                            <span key={u.user} className="import-wizard__chip">
                                {u.user}
                                {u.hash_format && <em>{u.hash_format}</em>}
                            </span>
                        ))}
                    </div>
                </section>
            )}

            {crontab.length > 0 && (
                <section className="import-wizard__report-section">
                    <h3><Clock size={15} aria-hidden="true" /> {t('app.importWizard.crontab', 'Crontab (')}{crontab.length})</h3>
                    <pre className="import-wizard__cron">{crontab.join('\n')}</pre>
                </section>
            )}
        </div>
    );
}

function ImportWizard() {
    const { t } = useTranslation();
    const toast = useToast();
    const { confirm } = useConfirm();
    const location = useLocation();
    const navigate = useNavigate();
    const saved = location.state?.siteImport;
    const [restoring, setRestoring] = useState(saved);
    const steps = [
        t('common.labels.source', 'Source'),
        t('app.importWizard.backupStep', 'Backup'),
        t('app.importWizard.analysis', 'Analysis'),
        t('app.importWizard.reviewStep', 'Review'),
        t('app.importWizard.runStep', 'Run'),
    ];

    // Wizard position: 1 source · 2 backup · 3 analyse · 4 review · 5 run
    const [step, setStep] = useState(1);
    const [sourceType, setSourceType] = useState(null);

    // Step 2 — the backup archive (file upload or fetch-by-URL)
    const [inputMode, setInputMode] = useState('upload');
    const [file, setFile] = useState(null);
    const [sourceUrl, setSourceUrl] = useState('');
    const [uploadProgress, setUploadProgress] = useState(null);
    const [dragActive, setDragActive] = useState(false);
    const [busy, setBusy] = useState(false);
    const dragCounter = useRef(0);
    const fileInputRef = useRef(null);

    // The server-side import record, polled while analyzing/running
    const [imp, setImp] = useState(null);

    // Keep only the record ID and unsubmitted selections in this history
    // entry. On reload, always fetch the current inventory and re-plan.
    const [draft, setDraft] = useState(saved?.options);
    const remember = (id, options) => {
        // Router transitions may be deferred. Invalidate the previous plan
        // and update controlled inputs in the same event as the selection.
        setDraft(options);
        navigate(location.pathname + location.search, {
            replace: true,
            state: { ...location.state, siteImport: id ? { id, options } : null },
        });
    };

    // Previous imports (history list)
    const [history, setHistory] = useState([]);
    const [historyLoading, setHistoryLoading] = useState(true);
    const [historyError, setHistoryError] = useState(null);
    // Set while polling the active import fails; cleared by the next good poll.
    const [pollError, setPollError] = useState(null);

    const logRef = useRef(null);

    const loadHistory = useCallback(async () => {
        try {
            const data = await api.getImports();
            setHistory(data.imports || []);
            setHistoryError(null);
        } catch (err) {
            setHistoryError(err);
        } finally {
            setHistoryLoading(false);
        }
    }, []);

    useEffect(() => { loadHistory(); }, [loadHistory]);

    useEffect(() => {
        if (!restoring?.id) return;
        let current = true;
        api.getImport(restoring.id).then(({ import: record }) => {
            if (!current) return;
            setSourceType(record.source_type);
            setImp(record);
            setStep(importStep(record, Boolean(restoring.options)));
        }).catch(error => {
            if (current) toast.error(t('app.importWizard.failedToLoadImport', "Couldn't load the import. {{message}}", { message: errorReason(error) }));
        }).finally(() => {
            if (current) setRestoring(null);
        });
        return () => { current = false; };
    }, [restoring, t, toast]);

    // Poll the active import every 2s while the backend is working on it.
    const status = imp?.status;
    // 'created' is only polled right after we fire analyze, so a slow status
    // flip to 'analyzing' doesn't strand the wizard.
    usePolling(async () => {
        try {
            const data = await api.getImport(imp.id);
            if (data.import) setImp(prev => prev?.id === imp.id && prev.status === status ? data.import : prev);
            setPollError(null);
        } catch (err) {
            // Keep polling (it may be transient), but say the status shown is
            // stale rather than letting it sit there looking live.
            setPollError(err);
        }
    }, POLL_MS, {
        enabled: Boolean(imp?.id)
            && (status === 'analyzing' || status === 'running' || status === 'created'),
        immediate: false,
    });

    // Autoscroll the live log pane as new lines arrive.
    const logText = imp?.log_text;
    useEffect(() => {
        if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
    }, [logText]);

    // Refresh history when a run settles so the list's pills stay honest.
    useEffect(() => {
        if (status === 'completed' || status === 'failed' || status === 'analyzed') loadHistory();
    }, [status, loadHistory]);

    const resetWizard = () => {
        setStep(1);
        setSourceType(null);
        setFile(null);
        setSourceUrl('');
        setUploadProgress(null);
        setImp(null);
        setPollError(null);
        remember(null);
    };

    const pickSource = (typeId) => {
        setSourceType(typeId);
        setStep(2);
    };

    // Step 2 → 3: upload (or hand over the URL), create the import record,
    // kick off analysis, then let the poller carry the status forward.
    const startAnalyse = async () => {
        setBusy(true);
        try {
            let source;
            if (inputMode === 'upload') {
                setUploadProgress(0);
                const uploaded = await api.uploadImportArchive(file, (pct) => setUploadProgress(pct));
                source = { upload_path: uploaded.upload_path };
            } else {
                source = { url: sourceUrl.trim() };
            }
            const created = await api.createImport(sourceType, source);
            const record = created.import;
            setImp(record);
            remember(record.id);
            setStep(3);
            await api.analyzeImport(record.id);
            // Reflect the analyze kick-off immediately; the poller takes over.
            setImp((prev) => (prev ? { ...prev, status: 'analyzing' } : prev));
        } catch (error) {
            toast.error(t('app.importWizard.importFailedToStart', "Couldn't start the import. {{message}}", { message: errorReason(error) }));
        } finally {
            setBusy(false);
            setUploadProgress(null);
        }
    };

    const startRun = async (options, fromStep = null) => {
        if (!imp?.id) return;
        setBusy(true);
        try {
            // A retry reuses the server's original selection, even after reload.
            await api.runImport(imp.id, fromStep, options);
            remember(imp.id);
            setImp((prev) => (prev ? { ...prev, status: 'running', error: null } : prev));
            setStep(5);
        } catch (error) {
            toast.error(t('app.importWizard.failedToStartTheImportRun', "Couldn't start the import run. {{message}}", { message: errorReason(error) }));
        } finally {
            setBusy(false);
        }
    };

    // Re-open a previous import at the right step for its status.
    const resumeImport = (record) => {
        setPollError(null);
        remember(record.id);
        setRestoring({ id: record.id });
    };

    const removeImport = async (record) => {
        const ok = await confirm({
            title: t('app.importWizard.deleteImport', 'Delete import?'),
            message: t('app.importWizard.thisRemovesTheImportRecordAnd', 'This removes the import record{{value}} and its uploaded archive.', { value: record.status === 'running' ? ' (currently running)' : '' }),
            confirmText: t('common.actions.delete', 'Delete'),
            variant: 'danger',
        });
        if (!ok) return;
        try {
            await api.deleteImport(record.id);
            if (imp?.id === record.id) resetWizard();
            await loadHistory();
            toast.success(t('app.importWizard.importDeleted', 'Import deleted'));
        } catch (error) {
            toast.error(t('app.importWizard.failedToDeleteImport', "Couldn't delete the import. {{message}}", { message: errorReason(error) }));
        }
    };

    // ── drag & drop (FileManager idiom: counter-based enter/leave) ──
    const onDragEnter = (e) => {
        e.preventDefault(); e.stopPropagation();
        dragCounter.current += 1;
        if (e.dataTransfer.items?.length > 0) setDragActive(true);
    };
    const onDragLeave = (e) => {
        e.preventDefault(); e.stopPropagation();
        dragCounter.current -= 1;
        if (dragCounter.current === 0) setDragActive(false);
    };
    const onDragOver = (e) => { e.preventDefault(); e.stopPropagation(); };
    const onDrop = (e) => {
        e.preventDefault(); e.stopPropagation();
        dragCounter.current = 0;
        setDragActive(false);
        if (e.dataTransfer.files?.length > 0) setFile(e.dataTransfer.files[0]);
    };

    const analysis = imp?.analysis || null;
    const canContinueFromBackup = inputMode === 'upload' ? !!file : sourceUrl.trim() !== '';

    const stepperIndex = step - 1;
    const sourceInfo = SOURCE_TYPES.find(source => source.id === sourceType);

    if (restoring) {
        return <PageLayout title={t('app.importWizard.importASite', 'Import a site')}><Spinner /></PageLayout>;
    }

    return (
        <PageLayout
            icon={<ArrowDownToLine size={18} />}
            title={t('app.importWizard.importASite', 'Import a site')}
            meta={t('app.importWizard.panelImport', 'Bring a site over from another control panel')}
            actions={(
                <>
                    {/* Imported sites often carry .htaccess rules — offer the translator here. */}
                    <HtaccessConverter />
                    {step > 1 && (
                        <Button variant="outline" size="sm" onClick={resetWizard} disabled={busy}>
                            {t('app.importWizard.startOver', 'Start over')}
                        </Button>
                    )}
                </>
            )}
        >
            <div className="import-wizard">
                {/* Stepper */}
                <ol className="import-wizard__stepper">
                    {steps.map((label, i) => (
                        <li
                            key={label}
                            aria-current={i === stepperIndex ? 'step' : undefined}
                            className={`import-wizard__step${i === stepperIndex ? ' is-active' : ''}${i < stepperIndex ? ' is-done' : ''}`}
                        >
                            <span className="import-wizard__step-dot">
                                {i < stepperIndex ? <CheckCircle2 size={14} aria-hidden="true" /> : i + 1}
                            </span>
                            <span className="import-wizard__step-label">{label}</span>
                        </li>
                    ))}
                </ol>

                {/* Step 1 — source type */}
                {step === 1 && (
                    <div className="import-wizard__panel">
                        <h2>{t('app.importWizard.whereIsTheSiteComingFrom', 'Where is the site coming from?')}</h2>
                        <div className="import-wizard__sources">
                            {SOURCE_TYPES.map((s) => (
                                <div key={s.id} className="import-wizard__source">
                                    <Button variant="unstyled"
                                        type="button"
                                        className="import-wizard__source-card"
                                        onClick={() => pickSource(s.id)}
                                    >
                                        <span className="import-wizard__source-ico">{s.Logo ? <s.Logo size={18} aria-hidden="true" /> : <Package size={18} aria-hidden="true" />}</span>
                                        <strong>{s.name}</strong>
                                        <span className="tip-chip">{s.format}</span>
                                        <ChevronRight size={16} className="import-wizard__source-chev" aria-hidden="true" />
                                    </Button>
                                    <InfoTip className="import-wizard__source-tip" title={s.name}>{s.description}</InfoTip>
                                </div>
                            ))}
                            <div className="import-wizard__source">
                                <Link to="/wordpress/ssh-import" className="import-wizard__source-card import-wizard__source-card--link">
                                    <span className="import-wizard__source-ico"><SiWordpress size={18} aria-hidden="true" /></span>
                                    <strong>{t('app.importWizard.wordpressOverSsh', 'WordPress over SSH')}</strong>
                                    <span className="tip-chip">{t('app.importWizard.liveSite', 'Live site')}</span>
                                    <ChevronRight size={16} className="import-wizard__source-chev" aria-hidden="true" />
                                </Link>
                                <InfoTip className="import-wizard__source-tip" title={t('app.importWizard.wordpressOverSsh', 'WordPress over SSH')}>{t('app.importWizard.pullALiveWordpressSiteStraight', 'Pull a live WordPress site straight from its current server. Opens the WordPress import surface.')}</InfoTip>
                            </div>
                        </div>
                    </div>
                )}

                {/* Step 2 — backup archive */}
                {step === 2 && (
                    <div className="import-wizard__panel">
                        <h2>{sourceInfo?.name} · {t('app.importWizard.provideTheBackupArchive', 'Provide the backup archive')}</h2>
                        {sourceType === 'plesk' && (
                            <p className="import-wizard__intro">{t('app.importWizard.pleskArchive', 'A complete backup of one Plesk Linux subscription, including website files and database dumps.')}</p>
                        )}
                        <div className="import-wizard__mode">
                            <Button variant="unstyled"
                                type="button"
                                className={`import-wizard__mode-btn${inputMode === 'upload' ? ' is-active' : ''}`}
                                onClick={() => setInputMode('upload')}
                            >
                                <Upload size={14} aria-hidden="true" /> {t('app.importWizard.uploadAFile', 'Upload a file')}
                            </Button>
                            <Button variant="unstyled"
                                type="button"
                                className={`import-wizard__mode-btn${inputMode === 'url' ? ' is-active' : ''}`}
                                onClick={() => setInputMode('url')}
                            >
                                <Link2 size={14} aria-hidden="true" /> {t('app.importWizard.fetchFromUrl', 'Fetch from URL')}
                            </Button>
                        </div>

                        {inputMode === 'upload' ? (
                            <div
                                className={`import-wizard__dropzone${dragActive ? ' is-drag' : ''}`}
                                onDragEnter={onDragEnter}
                                onDragOver={onDragOver}
                                onDragLeave={onDragLeave}
                                onDrop={onDrop}
                                onClick={() => fileInputRef.current?.click()}
                                role="button"
                                tabIndex={0}
                                onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') fileInputRef.current?.click(); }}
                            >
                                <input
                                    type="file"
                                    ref={fileInputRef}
                                    accept=".tar,.gz,.tgz,.tar.gz,.zip"
                                    className="import-wizard__file-input"
                                    onChange={(e) => setFile(e.target.files?.[0] || null)}
                                />
                                <Upload size={22} aria-hidden="true" />
                                {file ? (
                                    <p><strong>{file.name}</strong> · {formatBytes(file.size)}</p>
                                ) : (
                                    <p>{t('app.importWizard.dragTheBackupArchiveHereOr', 'Drag the backup archive here, or click to browse')}</p>
                                )}
                                <span className="import-wizard__muted">{sourceInfo?.format}</span>
                                {uploadProgress != null && (
                                    <div className="import-wizard__progress">
                                        {/* Inline width is the dynamic-progress pattern used by uploads elsewhere */}
                                        <div className="import-wizard__progress-fill" style={{ width: `${uploadProgress}%` }} />
                                    </div>
                                )}
                            </div>
                        ) : (
                            <div className="import-wizard__url">
                                <Label htmlFor="import-url">{t('app.importWizard.archiveUrl', 'Archive URL')}</Label>
                                <Input
                                    id="import-url"
                                    type="url"
                                    value={sourceUrl}
                                    onChange={(e) => setSourceUrl(e.target.value)}
                                    placeholder="https://old-server.example.com/backup-user.tar.gz"
                                    disabled={busy}
                                />
                                <span className="import-wizard__muted">{t('app.importWizard.thePanelDownloadsTheArchiveServer', 'The panel downloads the archive server-side, which helps when the backup is too large to route through your browser.')}</span>
                            </div>
                        )}

                        <div className="import-wizard__actions">
                            <Button variant="outline" onClick={() => setStep(1)} disabled={busy}>
                                <ArrowLeft size={14} /> {t('common.actions.back', 'Back')}
                            </Button>
                            <Button onClick={startAnalyse} disabled={busy || !canContinueFromBackup}>
                                {busy ? <><Spinner size="sm" /> {inputMode === 'upload' ? t('app.importWizard.uploading', 'Uploading…') : t('app.importWizard.starting', 'Starting…')}</> : <>{t('app.importWizard.analyseBackup', 'Analyse backup')} <ArrowRight size={14} /></>}
                            </Button>
                        </div>
                    </div>
                )}

                {/* Step 3 — analysis */}
                {step === 3 && (
                    <div className="import-wizard__panel">
                        <h2>{t('app.importWizard.analysis', 'Analysis')} {imp && <StatusPill status={imp.status} />}</h2>
                        {(status === 'analyzing' || status === 'created') && (
                            <div className="import-wizard__waiting">
                                <Spinner size="sm" />
                                <span>{t('app.importWizard.unpackingAndInspectingTheArchiveThis', 'Unpacking and inspecting the archive… this can take a few minutes for large backups.')}</span>
                            </div>
                        )}
                        {status === 'failed' && (
                            <div className="import-wizard__callout import-wizard__callout--danger">
                                <AlertTriangle size={16} aria-hidden="true" />
                                <div>
                                    <strong>{t('app.importWizard.analysisFailed', "Couldn't analyze it.")}</strong>
                                    <p>{imp.error || t('app.importWizard.archiveCouldNotBeAnalyzed', "Couldn't analyze the archive.")}</p>
                                </div>
                            </div>
                        )}
                        {pollError && (
                            <ErrorState
                                compact
                                message={t('app.importWizard.couldntRefreshImportStatus', "Couldn't refresh the import status. {{reason}}", { reason: pollError.message })}
                            />
                        )}
                        {analysis && <AnalysisReport analysis={analysis} />}
                        <div className="import-wizard__actions">
                            <Button variant="outline" onClick={resetWizard}>
                                <ArrowLeft size={14} /> {t('app.importWizard.startOver', 'Start over')}
                            </Button>
                            {status === 'failed' && (
                                <Button variant="outline" onClick={async () => {
                                    try {
                                        await api.analyzeImport(imp.id);
                                        setImp((prev) => (prev ? { ...prev, status: 'analyzing', error: null } : prev));
                                    } catch (error) {
                                        toast.error(t('app.importWizard.failedToReAnalyse', "Couldn't re-analyze. {{message}}", { message: errorReason(error) }));
                                    }
                                }}>
                                    <RotateCcw size={14} /> {t('app.importWizard.reAnalyse', 'Re-analyse')}
                                </Button>
                            )}
                            <Button onClick={() => {
                                remember(imp.id, importReview(analysis, draft ?? imp.options).options);
                                setStep(4);
                            }} disabled={busy || status !== 'analyzed' || !analysis}>
                                {t('app.importWizard.reviewImport', 'Review import')} <ArrowRight size={14} />
                            </Button>
                        </div>
                    </div>
                )}

                {/* Step 4 — review the selected site's server-side plan */}
                {step === 4 && analysis && (
                    <ImportReview
                        key={imp.id}
                        record={imp}
                        draft={draft}
                        onChange={options => remember(imp.id, options)}
                        onBack={() => setStep(3)}
                        onRun={startRun}
                        busy={busy}
                    />
                )}

                {/* Step 5 — run with live log */}
                {step === 5 && imp && (
                    <div className="import-wizard__panel">
                        <h2>
                            {t('app.importWizard.importRun', 'Import run')} <StatusPill status={imp.status} />
                            {imp.current_step && imp.status === 'running' && (
                                <span className="import-wizard__current-step">step: <code>{imp.current_step}</code></span>
                            )}
                        </h2>

                        <ImportPlan plan={imp.result?.plan} />
                        <ImportWarnings warnings={imp.result?.warnings} />
                        {imp.status === 'failed' && (
                            <div className="import-wizard__callout import-wizard__callout--danger">
                                <AlertTriangle size={16} aria-hidden="true" />
                                <div>
                                    <strong>{t('app.importWizard.failedAtStep', 'Failed at step')} <code>{imp.current_step || 'unknown'}</code>.</strong>
                                    <p>{imp.error || t('app.importWizard.importRunFailed', "Couldn't finish the import.")}</p>
                                </div>
                            </div>
                        )}
                        {imp.status === 'completed' && (
                            <div className="import-wizard__callout import-wizard__callout--success">
                                <CheckCircle2 size={16} aria-hidden="true" />
                                <div>
                                    <strong>
                                        {imp.result?.files_copied ? t('app.importWizard.filesImported', 'Site files imported') : t('app.importDumpModal.importFinished', 'Import finished')}
                                        {imp.result?.app_name && <> · {imp.result.app_name}</>}
                                    </strong>
                                    <ol>
                                        <li>{t('app.importWizard.deploySite', 'Check the database settings and make sure the matching PHP-FPM version is running on this server.')}</li>
                                        {imp.result?.app_id && (
                                            <li>
                                                <Link to={`/services/${imp.result.app_id}/settings/domain`}>{t('app.importWizard.testHost', 'Set up a temporary hostname')}</Link>
                                                {' '}{t('app.importWizard.testHostVisibility', 'Attaching a hostname can make the site public. Use a test address you control.')}
                                            </li>
                                        )}
                                        <li>{t('app.importWizard.previewSite', 'Preview the site on a temporary address. Check the homepage, links, uploads and sign-in.')}</li>
                                        <li>{t('app.importWizard.cutover', 'Sync any new data before changing DNS. Keep the old site available until you verify the switch.')}</li>
                                    </ol>
                                    <Link to="/domains">{t('app.importWizard.reviewDns', 'Review domains and DNS')}</Link>
                                </div>
                            </div>
                        )}

                        {pollError && (
                            <ErrorState
                                compact
                                message={t('app.importWizard.couldntRefreshImportStatus', "Couldn't refresh the import status. {{reason}}", { reason: pollError.message })}
                            />
                        )}

                        <pre ref={logRef} className="import-wizard__log">
                            {imp.log_text || t('app.importWizard.waitingForLogOutput', 'Waiting for log output…')}
                        </pre>

                        <div className="import-wizard__actions">
                            <Button variant="outline" onClick={resetWizard} disabled={busy}>
                                <ArrowLeft size={14} /> {t('app.importWizard.newImport', 'New import')}
                            </Button>
                            {imp.status === 'failed' && (
                                <Button onClick={() => startRun(null, imp.current_step)} disabled={busy}>
                                    {busy ? <><Spinner size="sm" /> {t('app.importWizard.starting', 'Starting…')}</> : <><RotateCcw size={14} /> {t('app.importWizard.retryFromFailedStep', 'Retry from failed step')}</>}
                                </Button>
                            )}
                            {imp.status === 'completed' && (
                                <Button asChild>
                                    {imp.result?.app_id ? (
                                        <Link to={`/services/${imp.result.app_id}`}>{t('app.importWizard.openService', 'Open imported service')}</Link>
                                    ) : (
                                        <Link to="/services">{t('app.importWizard.goToServices', 'Go to services')}</Link>
                                    )}
                                </Button>
                            )}
                        </div>
                    </div>
                )}

                {/* Previous imports */}
                <section className="import-wizard__history">
                    <h2>{t('app.importWizard.previousImports', 'Previous imports')}</h2>
                    {historyError && history.length > 0 && (
                        <ErrorState compact error={historyError} onRetry={loadHistory} />
                    )}
                    {historyLoading ? (
                        <p className="import-wizard__muted">{t('common.loading', 'Loading…')}</p>
                    ) : historyError && history.length === 0 ? (
                        <ErrorState
                            title={t('app.importWizard.couldntLoadPreviousImports', "Couldn't load previous imports.")}
                            error={historyError}
                            onRetry={loadHistory}
                        />
                    ) : history.length === 0 ? (
                        <p className="import-wizard__muted">{t('app.importWizard.noImportsYet', 'No imports yet.')}</p>
                    ) : (
                        <ul className="import-wizard__history-list">
                            {history.map((rec) => (
                                <li key={rec.id} className="import-wizard__history-item">
                                    <StatusPill status={rec.status} />
                                    <span className="import-wizard__history-src">{rec.source_type}</span>
                                    <span className="import-wizard__history-when">
                                        {rec.created_at ? formatDateTime(rec.created_at) : '—'}
                                    </span>
                                    <span className="import-wizard__history-actions">
                                        <Button variant="ghost" size="sm" onClick={() => resumeImport(rec)} disabled={busy}>
                                            {rec.status === 'running' || rec.status === 'analyzing' ? t('app.importWizard.resume', 'Resume') : t('app.importWizard.view', 'View')}
                                        </Button>
                                        <Button variant="ghost" size="sm" onClick={() => removeImport(rec)} disabled={busy || ['running', 'analyzing'].includes(rec.status)} aria-label={t('app.importWizard.deleteImport3', 'Delete import')}>
                                            <Trash2 size={14} />
                                        </Button>
                                    </span>
                                </li>
                            ))}
                        </ul>
                    )}
                </section>
            </div>
        </PageLayout>
    );
}

export default ImportWizard;
