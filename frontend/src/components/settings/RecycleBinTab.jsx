import { useCallback, useEffect, useMemo, useState } from 'react';
import { Trash2, Undo2 } from 'lucide-react';
import api from '@/services/api';
import { useToast } from '@/contexts/useToast.js';
import { useAuth } from '@/contexts/useAuth.js';
import { Button } from '@/components/ui/button';
import EmptyState from '@/components/EmptyState';
import ErrorState from '@/components/ErrorState';
import { Pill, DataTable, DataTableFooter } from '@/components/ds';
import {
    useTableChrome, GridViewPicker, GridChips, GridFilterDrawer,
} from '@/components/ds/grid';
import { useTableSort } from '@/hooks/useTableSort';
import { useColumnVisibility } from '@/hooks/useColumnVisibility';
import { useConfirm } from '@/hooks/useConfirm';
import { useTranslation } from 'react-i18next';
import { toastError } from '@/utils/errorMessage';
import { formatDate } from '@/utils/intl';

// Built-in saved views. Neither one names a `kind`: the registry decides what
// lands here, so a preset that spelled out 'domain' would be a list this file
// otherwise never hard-codes, and it would go stale the day a new model becomes
// restorable. Narrowing to one type is the Type column's own menu — it offers
// exactly the values present, with live counts, and combines with everything
// else. These two answer the questions no column menu can.
const RECYCLEBIN_VIEWS = [
    {
        // Oldest deletion first — the rows closest to being reaped by the
        // retention window, which is the only deadline this page has. The
        // default order (newest first) puts them at the very bottom.
        name: 'Closest to purge',
        state: {
            sorts: [{ key: 'deleted_at', direction: 'asc' }],
            hiddenKeys: [],
            groupBy: null,
            columnFilters: { match: 'all', rules: [] },
        },
    },
    {
        // No rules: everything, bucketed by what it is. The group headers carry
        // the per-type counts, so this answers "what kind of thing have we been
        // deleting" without a fixed row of chips to keep in sync.
        name: 'By type',
        state: {
            sorts: [{ key: 'deleted_at', direction: 'desc' }],
            hiddenKeys: [],
            groupBy: 'kind',
            columnFilters: { match: 'all', rules: [] },
        },
    },
];

function PurgeImpact({ impact }) {
    const { t } = useTranslation();
    const removing = impact.volumes.filter(v => v.remove).map(v => v.name);
    const keeping = impact.volumes.filter(v => !v.remove).map(v => v.name);
    return (
        <span className="recyclebin__impact">
            {impact.remote ? (
                <span>{t('app.recycleBinTab.remoteData', 'Remote files and volumes will remain on the target server.')}</span>
            ) : (
                <>
                    {impact.remove_directory && (
                        <strong>{t('app.recycleBinTab.deleteTree', 'The managed service directory and its contents will be deleted.')}</strong>
                    )}
                    {!impact.remove_data && (
                        <span>{t('app.recycleBinTab.keepData', 'The service directory and data volumes will be kept.')}</span>
                    )}
                    {removing.length > 0 && (
                        <strong>{t('app.recycleBinTab.removeVolumes', 'Docker will try to delete {{names}}.', { names: removing.join(', ') })}</strong>
                    )}
                    {keeping.length > 0 && (
                        <span>{t('app.recycleBinTab.keepVolumes', 'Docker will keep {{names}}.', { names: keeping.join(', ') })}</span>
                    )}
                    {!impact.volumes_verified && (
                        <strong>{t('app.recycleBinTab.unverified', 'Some volume names could not be verified. Check the Compose project first.')}</strong>
                    )}
                </>
            )}
            {impact.consumers.length > 0 && (
                <span>
                    <strong>{t('app.recycleBinTab.lostAttachments', 'These services will lose their attachments.')}</strong>
                    {impact.consumers.map(consumer => (
                        <span key={`${consumer.app_id}-${consumer.kind}`}>
                            {consumer.name} · {consumer.kind}
                            {consumer.in_recycle_bin && t('app.recycleBinTab.alreadyDeleted', ' (in the recycle bin)')}
                        </span>
                    ))}
                </span>
            )}
        </span>
    );
}

export default function RecycleBinTab() {
    const { t } = useTranslation();
    const toast = useToast();
    const { isAdmin } = useAuth();
    const [items, setItems] = useState([]);
    const [retentionDays, setRetentionDays] = useState(30);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState(null);
    const [loaded, setLoaded] = useState(false);
    const [busyId, setBusyId] = useState(null);
    const { confirm } = useConfirm();

    // Lifted out of <DataTable> so a saved view can capture them. The storage
    // keys are the ones DataTable derived from storageKey="serverkit-table-
    // recyclebin", so a persisted sort or hidden column survives.
    const { sorts, setSorts } = useTableSort({
        defaultSorts: [{ key: 'deleted_at', direction: 'desc' }],
        storageKey: 'serverkit-table-recyclebin-sort',
    });
    const { hiddenKeys, setHiddenKeys } = useColumnVisibility({
        storageKey: 'serverkit-table-recyclebin-cols',
    });
    // Not persisted on its own: a grouping worth keeping is a saved view.
    const [groupBy, setGroupBy] = useState(null);

    const load = useCallback(async () => {
        try {
            setLoading(true);
            const data = await api.getRecycleBin();
            setItems(data.items || []);
            setRetentionDays(data.retention_days ?? 30);
            setLoaded(true);
            setLoadError(null);
        } catch (err) {
            setLoadError(err);
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => { load(); }, [load]);

    const rowKey = (row) => `${row.kind}:${row.id}`;

    const restore = async (row) => {
        setBusyId(rowKey(row));
        try {
            const res = await api.restoreRecord(row.kind, row.id);
            // Three outcomes, not two: the side effect FAILED (warning), it
            // succeeded but left something the user should know (notice — a
            // domain that came back without its certificate), or it just worked.
            if (res?.warning) toast.error(res.warning);
            else if (res?.item?.notice) toast.warning(res.item.notice);
            else toast.success(t('app.recycleBinTab.restored', 'Restored {{noun}} "{{label}}"', { noun: row.noun, label: row.label }));
            await load();
        } catch (err) {
            toastError(toast, t('app.recycleBinTab.restoreFailed', "Couldn't restore it."), err);
        } finally {
            setBusyId(null);
        }
    };

    const purge = async (row) => {
        setBusyId(rowKey(row));
        try {
            const impact = row.kind === 'application' ? await api.getAppPurgeImpact(row.id) : null;
            if (impact && !impact.in_recycle_bin) {
                await load();
                return;
            }
            const approved = await confirm({
                variant: 'danger',
                title: t('app.recycleBinTab.permanentlyDelete', 'Permanently delete "{{value}}"?', { value: row.label }),
                message: t('app.recycleBinTab.thisCannotBeUndoneTheRecord', 'This cannot be undone. The record is removed from the database for good.'),
                details: impact ? <PurgeImpact impact={impact} /> : `${row.noun} · deleted ${row.deleted_at?.slice(0, 10) || ''}`,
                confirmText: t('app.recycleBinTab.deletePermanently', 'Delete permanently'),
            });
            if (!approved) return;
            await api.purgeRecord(row.kind, row.id);
            toast.success(t('app.recycleBinTab.permanentlyDeleted', 'Permanently deleted "{{label}}"', { label: row.label }));
            await load();
        } catch (err) {
            toastError(toast, t('app.recycleBinTab.deleteFailed', "Couldn't delete it."), err);
        } finally {
            setBusyId(null);
        }
    };

    const columns = useMemo(() => [
        {
            key: 'label',
            headerKey: 'app.recycleBinTab.record', header: 'Record',
            sortable: true,
            hideable: false,
            type: 'text',
            value: (r) => r.label,
            render: (r) => (
                <div className="sk-cell-name">
                    <span>
                        {r.label}
                        {r.description && <div className="sk-cell-sub">{r.description}</div>}
                    </span>
                </div>
            ),
        },
        {
            key: 'kind',
            headerKey: 'common.labels.type', header: 'Type',
            sortable: true,
            type: 'enum',
            groupable: true,
            // `groupValue` spelled out because grouping otherwise falls back to
            // row[key] — the raw registry slug ('saved_view'), where every
            // other surface here reads the noun ('saved view').
            value: (r) => r.noun,
            groupValue: (r) => r.noun,
            render: (r) => <Pill kind="gray">{r.noun}</Pill>,
        },
        {
            key: 'deleted_at',
            headerKey: 'app.recycleBinTab.deleted', header: 'Deleted',
            sortable: true,
            type: 'date',
            value: (r) => r.deleted_at,
            render: (r) => {
                if (!r.deleted_at) return <span className="dom-dash">—</span>;
                const when = new Date(r.deleted_at);
                const days = Math.floor((Date.now() - when.getTime()) / 86400000);
                const left = retentionDays - days;
                return (
                    <div>
                        <div className="sk-cell-dim">{formatDate(when)}</div>
                        <div className={`sk-cell-sub ${left <= 3 ? 'is-urgent' : ''}`}>
                            {left > 0 ? t('app.recycleBinTab.purgesInDays', 'purges in {{days}}d', { days: left }) : t('app.recycleBinTab.pastRetention', 'past retention')}
                        </div>
                    </div>
                );
            },
        },
        {
            key: '__actions',
            header: '',
            sortable: false,
            hideable: false,
            className: 'text-right',
            render: (r) => (
                <div className="recyclebin__rowactions">
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={busyId === rowKey(r)}
                        onClick={() => restore(r)}
                    >
                        <Undo2 size={14} /> {t('common.actions.restore', 'Restore')}
                    </Button>
                    {isAdmin && (
                        <Button
                            variant="ghost"
                            size="sm"
                            className="recyclebin__purge"
                            disabled={busyId !== null}
                            onClick={() => purge(r)}
                            title={t('app.recycleBinTab.deletePermanently', 'Delete permanently')}
                            aria-label={t('app.recycleBinTab.deletePermanently2', 'Delete {{label}} permanently', { label: r.label })}
                        >
                            <Trash2 size={14} />
                        </Button>
                    )}
                </div>
            ),
        },
    ], [busyId, isAdmin, retentionDays]); // eslint-disable-line react-hooks/exhaustive-deps

    // Single table on this tab, so no `urlScope` — the shareable link keeps
    // the plain `?view=` every other single-table page produces. No `pageState`
    // either: everything this page can narrow by now lives in the envelope's
    // shared keys, so a view saved here is the same shape as anywhere else.
    const chrome = useTableChrome({
        columns,
        rows: items,
        viewPageKey: 'settings-recyclebin',
        builtinViews: RECYCLEBIN_VIEWS,
        noun: 'items',
        sorts,
        setSorts,
        hiddenKeys,
        setHiddenKeys,
        groupBy,
        setGroupBy,
    });

    return (
        <div className="settings-section recyclebin">
            {loading ? (
                <EmptyState loading loadingVariant="table" title={t('app.recycleBinTab.loadingDeletedRecords', 'Loading deleted records…')} />
            ) : loadError && (!loaded || items.length === 0) ? (
                <ErrorState
                    title={t('app.recycleBinTab.couldntLoadRecycleBin', "Couldn't load the recycle bin.")}
                    error={loadError}
                    onRetry={load}
                />
            ) : items.length === 0 ? (
                <EmptyState
                    icon={Trash2}
                    title={t('app.recycleBinTab.nothingDeleted', 'Nothing deleted')}
                    description={t('app.recycleBinTab.recordsYouDeleteLandHereFirst', 'Records you delete land here first, so a mistake is a click away from being undone.')}
                />
            ) : (
                <>
                    {loadError && <ErrorState compact error={loadError} onRetry={load} />}
                    <GridViewPicker
                        {...chrome.pickerProps}
                        tools={{ ...chrome.toolsProps, onRefresh: load }}
                        label="items"
                    />

                    <GridChips {...chrome.chipProps} />

                    <DataTable
                        columns={chrome.columns}
                        data={items}
                        keyField={rowKey}
                        sorts={sorts}
                        onSortsChange={setSorts}
                        {...chrome.tableProps}
                        groupBy={groupBy}
                        onGroupByChange={setGroupBy}
                        footer={(
                            <DataTableFooter
                                shown={chrome.shownCount}
                                total={items.length}
                                noun="item"
                            />
                        )}
                    />
                </>
            )}

            <GridFilterDrawer {...chrome.drawerProps} />

        </div>
    );
}
