import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import api from '../../services/api';
import { Sparkline } from '@/components/ds';
import { formatCompactNumber, formatNumber, formatPercent } from '@/utils/intl';
import { formatBytes } from '@/utils/formatBytes';

// Minute points folded into this many bins, so a 24h window draws 48 points.
const BINS = 48;

function fold(points, pick, combine) {
    if (!points.length) return [];
    const size = Math.max(1, Math.ceil(points.length / BINS));
    const out = [];
    for (let i = 0; i < points.length; i += size) {
        const bin = points.slice(i, i + size);
        const values = bin.map(pick).filter(Number.isFinite);
        out.push(values.length && bin.every((p) => p.coverage === 'complete') ? combine(values) : null);
    }
    return out;
}

const sum = (xs) => xs.reduce((a, b) => a + b, 0);
const max = (xs) => xs.reduce((a, b) => Math.max(a, b ?? 0), 0);

function formatMs(ms) {
    if (ms === null || ms === undefined) return '-';
    return ms >= 1000
        ? `${formatNumber(ms / 1000, { maximumFractionDigits: 1 })} s`
        : `${formatNumber(ms)} ms`;
}

// Requests / errors / latency / cache from the timed nginx log.
export default function RequestMetricsCard({ appId }) {
    const { t } = useTranslation();
    const [data, setData] = useState(null);

    useEffect(() => {
        let cancelled = false;
        api.getAppRequestMetrics(appId, '24h')
            .then((res) => { if (!cancelled) setData(res); })
            .catch(() => {});
        return () => { cancelled = true; };
    }, [appId]);

    const summary = data?.summary;
    if (!summary || Number(data.app_id) !== Number(appId)) return null;
    const coverage = data.coverage || {};
    const unknown = coverage.state === 'unknown';
    const partial = coverage.state === 'partial';
    const points = data.points || [];

    const stats = [
        {
            key: 'requests',
            label: t('app.requestMetrics.requests', 'Requests'),
            value: partial && !summary.requests ? '—' : formatCompactNumber(summary.requests),
            series: fold(points, (p) => p.requests, sum),
        },
        {
            key: 'errors',
            label: t('app.requestMetrics.errorRate', '5xx rate'),
            value: summary.error_rate == null ? '—' : formatPercent(summary.error_rate * 100, { decimals: 1 }),
            series: fold(points, (p) => p.status_5xx, sum),
            tone: 'error',
        },
        {
            key: 'upstream',
            label: t('app.requestMetrics.upstream', 'Upstream p95'),
            value: formatMs(summary.upstream_p95_ms),
            series: fold(points, (p) => p.upstream_p95_ms, max),
        },
        {
            key: 'latency',
            label: t('app.requestMetrics.p95', 'p95 latency'),
            value: formatMs(summary.p95_ms),
            series: fold(points, (p) => p.p95_ms, max),
        },
        {
            key: 'cache',
            label: t('app.requestMetrics.cacheHit', 'Cache hit ratio'),
            value: summary.cache_hit_ratio === null
                ? t('app.requestMetrics.notCached', 'Not cached')
                : formatPercent(summary.cache_hit_ratio * 100),
        },
    ];

    return (
        <div className="overview-tab__card overview-tab__card--full request-metrics">
            <div className="overview-tab__card-header-row">
                <h3 className="overview-tab__card-title">
                    {t('app.requestMetrics.title', 'Traffic')}
                </h3>
                <span className="request-metrics__window">
                    {t('app.requestMetrics.last24h', 'Last 24 hours')}
                </span>
            </div>
            {(partial || unknown) && (
                <p className="request-metrics__label">
                    {unknown
                        ? t('app.requestMetrics.unknown', 'Traffic is unknown. No recent log samples are available.')
                        : t('app.requestMetrics.partial', 'Partial coverage. Totals include observed requests only.')}
                    {' '}
                    {coverage.stale && !unknown && t('app.requestMetrics.stale', 'The latest sample is stale.')}
                    {' '}
                    {coverage.last_sample_at && t('app.requestMetrics.quality', '{{lag}} unread · {{lost}} known loss · {{bad}} unparsed lines', {
                        lag: formatBytes(coverage.lag_bytes),
                        lost: formatBytes(coverage.dropped_bytes),
                        bad: formatNumber(coverage.unparsed),
                    })}
                </p>
            )}
            {!unknown && <div className="request-metrics__grid">
                {stats.map((stat) => (
                    <div key={stat.key} className="request-metrics__stat">
                        <span className="request-metrics__label">{stat.label}</span>
                        <span className="request-metrics__value">{stat.value}</span>
                        {stat.series?.some((v) => v > 0) && (
                            <Sparkline
                                data={stat.series}
                                width={160}
                                height={28}
                                color={stat.tone === 'error' ? 'var(--red)' : undefined}
                                className="request-metrics__spark"
                            />
                        )}
                    </div>
                ))}
            </div>}
        </div>
    );
}
