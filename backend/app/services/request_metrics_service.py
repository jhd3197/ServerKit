"""Per-app request rate, errors and latency from nginx access logs.

A one-minute builtin tick (``builtin.request_metrics``) tails each live app's
``/var/log/nginx/<app>.access.log`` from a stored byte offset. It never
re-parses a whole day, and it rolls the new lines up into
:class:`AppRequestMetric` rows at two levels:

  * ``minute`` rows, kept ``MINUTE_RETENTION_HOURS``
  * ``hour`` rows, kept ``HOUR_RETENTION_DAYS``

Both levels are written on ingest, and old rows are pruned on the same tick,
so the table's size is bounded from day one. Tables like this one filled the
disk before.

Lines in the timed format (``NginxService.TIMED_LOG_FORMAT``) contribute
latency and cache status. Plain combined lines, from vhosts written before the
format existed, still count toward requests, status classes and bytes.

Cursor handling:
  * offsets live in one SystemSettings JSON row, keyed by path, with the
    file's inode;
  * on rotation (the inode changed), the tail of ``<log>.1`` is finished first
    when it is still the file we were reading, then the new file is read from 0;
  * on truncation (``copytruncate``) reading restarts from 0;
  * one tick drains at most ``MAX_READ_BYTES`` per app, oldest records first,
    sharing that budget across the rotated and current files;
  * only complete lines are consumed. A half-written last line waits for the
    next tick.
"""
import logging
import math
import os
from datetime import datetime, timedelta, timezone

from app import db
from app.services.access_log import parse_line

logger = logging.getLogger(__name__)

CURSOR_SETTING_KEY = 'request_metrics_cursors'

MINUTE_RETENTION_HOURS = 48
HOUR_RETENTION_DAYS = 30
MAX_READ_BYTES = 16 * 1024 * 1024
STALE_AFTER = timedelta(minutes=2)

# Upper bounds (ms) of the latency histogram buckets; one extra overflow
# bucket follows the last bound. Percentiles are reported as the upper bound
# of the bucket the rank falls in.
LATENCY_BUCKETS_MS = (1, 2, 5, 10, 25, 50, 100, 250, 500,
                      1000, 2500, 5000, 10000, 30000)
HIST_LEN = len(LATENCY_BUCKETS_MS) + 1

# $upstream_cache_status → the four counters kept per row.
_CACHE_CLASS = {
    'HIT': 'cache_hit', 'REVALIDATED': 'cache_hit',
    'MISS': 'cache_miss', 'EXPIRED': 'cache_miss',
    'BYPASS': 'cache_bypass',
    'STALE': 'cache_stale', 'UPDATING': 'cache_stale',
}

_COUNTERS = ('requests', 'status_2xx', 'status_3xx', 'status_4xx',
             'status_5xx', 'bytes_sent', 'timed_requests',
             'cache_hit', 'cache_miss', 'cache_bypass', 'cache_stale')

PERIODS = {
    '1h': ('minute', timedelta(hours=1)),
    '24h': ('minute', timedelta(hours=24)),
    '7d': ('hour', timedelta(days=7)),
    '30d': ('hour', timedelta(days=30)),
}


def hist_index(ms):
    for i, bound in enumerate(LATENCY_BUCKETS_MS):
        if ms <= bound:
            return i
    return len(LATENCY_BUCKETS_MS)


def percentile(hist, p):
    """Upper bucket bound holding the ``p`` quantile (0 < p <= 1), or None.

    A rank in the overflow bucket reports the last bound — "at least this".
    """
    total = sum(hist)
    if total <= 0:
        return None
    rank = max(1, math.ceil(p * total))
    seen = 0
    for i, count in enumerate(hist):
        seen += count
        if seen >= rank:
            return LATENCY_BUCKETS_MS[min(i, len(LATENCY_BUCKETS_MS) - 1)]
    return LATENCY_BUCKETS_MS[-1]


def _floor(when, level):
    if level == 'hour':
        return when.replace(minute=0, second=0, microsecond=0)
    return when.replace(second=0, microsecond=0)


def _empty_acc():
    acc = {k: 0 for k in _COUNTERS}
    acc['latency_sum_ms'] = 0.0
    acc['hist'] = [0] * HIST_LEN
    acc['upstream'] = [0] * HIST_LEN
    acc['groups'] = {}
    return acc


_DECISIONS = ('observed', 'passed', 'rejected', 'delayed', 'would_reject',
              'would_delay', 'success_2xx', 'status_5xx')


def _merge_distributions(target, source):
    """Merge the same bounded histograms and group counters on write and read."""
    for key in ('hist', 'upstream'):
        hist = source.get(key)
        if (isinstance(hist, list) and len(hist) == HIST_LEN
                and all(isinstance(n, int) and n >= 0 for n in hist)):
            target[key] = [a + b for a, b in zip(target[key], hist)]
    groups = source.get('groups')
    if not isinstance(groups, dict):
        return
    for group in ('public', 'excluded'):
        counts = groups.get(group)
        if isinstance(counts, dict):
            bucket = target['groups'].setdefault(group, dict.fromkeys(_DECISIONS, 0))
            for key in _DECISIONS:
                if isinstance(counts.get(key), int):
                    bucket[key] += counts[key]


def _add_line(acc, rec):
    acc['requests'] += 1
    cls = rec['status'] // 100
    if 2 <= cls <= 5:
        acc[f'status_{cls}xx'] += 1
    acc['bytes_sent'] += rec['bytes']
    if rec['rt_ms'] is not None:
        acc['timed_requests'] += 1
        acc['latency_sum_ms'] += rec['rt_ms']
        acc['hist'][hist_index(rec['rt_ms'])] += 1
    if rec['upstream_ms'] is not None:
        acc['upstream'][hist_index(rec['upstream_ms'])] += 1
    if rec['group']:
        groups = acc['groups']
        if rec['group'] not in groups:
            groups[rec['group']] = dict.fromkeys(_DECISIONS, 0)
        counts = groups[rec['group']]
        counts['observed'] += 1
        if rec['decision']:
            counts[rec['decision']] += 1
        if cls == 2:
            counts['success_2xx'] += 1
        elif cls == 5:
            counts['status_5xx'] += 1
    counter = _CACHE_CLASS.get(rec['cache'] or '')
    if counter:
        acc[counter] += 1


def _record_coverage(cursor, previous, app_id, now, rolled, dropped, bad):
    """Keep a bounded history of uncertain intervals with the committed offset."""
    stamp = _floor(now, 'minute').isoformat()
    first = min((b for level, b in rolled if level == 'minute'), default=now)
    first = _floor(min(first, now), 'minute').isoformat()
    cursor.update(
        app_id=app_id, last_sample_at=now.isoformat(),
        since=previous.get('since', first),
        through=previous.get('through') if cursor['lag_bytes'] else stamp,
    )
    cutoff = (now - timedelta(days=HOUR_RETENTION_DAYS)).isoformat()
    gaps = [g for g in previous.get('gaps', []) if g[1] >= cutoff]
    gap = cursor.pop('gap', False)
    if bad or dropped or gap:
        start = min(previous.get('through') or cursor['since'], first)
        gaps.append([start, stamp, dropped, bad])
    # Merge the oldest spans conservatively if errors persist. Never let a
    # noisy app grow the settings row indefinitely or turn loss into zeros.
    if len(gaps) > 64:
        a, b = gaps[:2]
        gaps[:2] = [[min(a[0], b[0]), b[1], a[2] + b[2], a[3] + b[3]]]
    cursor['gaps'] = gaps


def _app_cursor(app_id):
    from app.models.system_settings import SystemSettings

    cursors = SystemSettings.get(CURSOR_SETTING_KEY)
    cursors = cursors.values() if isinstance(cursors, dict) else []
    return next((c for c in cursors if isinstance(c, dict) and c.get('app_id') == app_id), {})


def _coverage(cursor, start, end, level, now):
    last = cursor.get('last_sample_at')
    stale = not last or cursor.get('unavailable') or now - datetime.fromisoformat(last) > STALE_AFTER
    through = cursor.get('through')
    since = cursor.get('since')
    gaps = [g for g in cursor.get('gaps', []) if g[1] >= start.isoformat()]
    coverage = {
        'last_sample_at': last + 'Z' if last else None,
        'lag_bytes': cursor.get('lag_bytes', 0),
        'dropped_bytes': sum(g[2] for g in gaps),
        'unparsed': sum(g[3] for g in gaps),
        'gaps': len(gaps),
        'stale': bool(stale),
    }
    step = timedelta(hours=1) if level == 'hour' else timedelta(minutes=1)

    def state(at, has_data):
        low = at.isoformat()
        high = (at + step).isoformat()
        if not since or high <= since or not through or low > through:
            return 'partial' if has_data else 'unknown'
        if (low < since or (at == end and (stale or coverage['lag_bytes']))
                or (at < end and (at + step - timedelta(minutes=1)).isoformat() > through)
                or any(a < high and b >= low for a, b, _, _ in gaps)):
            return 'partial'
        return 'complete'

    return coverage, state


def _policy_windows(events, rows, start, end, point_state):
    """Compare equal numbers of closed, single-policy minutes within the series."""
    if not isinstance(events, list) or not events:
        return None
    minute = timedelta(minutes=1)
    spans = []
    try:
        for i, event in enumerate(reversed(events[-2:])):
            # Discard both boundary minutes, even on a fast in-place reload.
            low = max(start, _floor(datetime.fromisoformat(event['since']), 'minute') + minute)
            high = min(end, _floor(datetime.fromisoformat(event['until']), 'minute')) if i else end
            if low >= high:
                break
            spans.append((event, low, high))
    except (TypeError, KeyError, ValueError):
        return None
    if not spans:
        return []
    duration = min(high - low for _, low, high in spans)
    windows = []
    for event, _, high in spans:
        at = high - duration
        acc = _empty_acc()
        states = set()
        while at < high:
            row = rows.get(at)
            states.add(point_state(at, row is not None))
            if row:
                for key in ('requests', 'status_2xx', 'status_5xx'):
                    acc[key] += int(getattr(row, key) or 0)
                _merge_distributions(acc, row.get_distributions())
            at += minute
        coverage = ('complete' if states == {'complete'} else
                    'unknown' if states == {'unknown'} else 'partial')
        windows.append({
            'mode': event.get('mode'), 'revision': event.get('revision'),
            'from': (high - duration).isoformat() + 'Z', 'until': high.isoformat() + 'Z',
            'minutes': duration // minute, 'coverage': {'state': coverage},
            'summary': {
                **{k: acc[k] for k in ('requests', 'status_2xx', 'status_5xx')},
                'upstream_p95_ms': percentile(acc['upstream'], 0.95),
                'protection': {'groups': acc['groups']},
            },
        })
    return windows


class RequestMetricsService:

    # ------------------------------------------------------------------ #
    # Reading new lines
    # ------------------------------------------------------------------ #

    @staticmethod
    def _read_from(path, st, offset, budget, discarding, rotated=False):
        """Drain whole lines without crossing a tick's shared byte budget."""
        with open(path, 'rb') as fh:
            opened = os.fstat(fh.fileno())
            if opened.st_ino != st.st_ino or opened.st_size < st.st_size:
                # The file changed between stat and open. Retry from the last
                # committed cursor next tick instead of reading another inode.
                raise OSError('log changed during sampling')
            fh.seek(offset)
            data = fh.read(min(budget, st.st_size - offset))
        consumed = len(data)
        at_end = offset + consumed == st.st_size
        dropped = 0
        if discarding or (b'\n' not in data and consumed == MAX_READ_BYTES):
            # A line longer than the entire budget would stall every tick.
            # Discard through its newline, even when it spans several reads.
            end = data.find(b'\n')
            discarding = end < 0
            dropped = consumed if discarding else end + 1
            data = data[dropped:]
        end = data.rfind(b'\n') + 1
        if rotated and at_end:
            # A closed rotation cannot finish a torn last record.
            dropped += len(data) - end
        lines = data[:end].decode('utf-8', errors='replace').splitlines()
        return lines, offset + dropped + end, dropped, discarding, consumed

    @classmethod
    def read_new_lines(cls, path, cursor):
        """Read oldest first. No cursor result means retry the committed offset."""
        path = os.fspath(path)
        cursor = cursor or {}
        offset = int(cursor.get('off') or 0)
        discarding = cursor.get('discarding', False)
        budget = MAX_READ_BYTES
        dropped = 0
        gap = False
        lines = []
        try:
            current = os.stat(path)
            if cursor.get('ino') not in (None, current.st_ino):
                try:
                    old = os.stat(path + '.1')
                except FileNotFoundError:
                    old = None
                if old and old.st_ino == cursor['ino'] and old.st_size >= offset:
                    lines, offset, dropped, discarding, used = cls._read_from(
                        path + '.1', old, offset, budget, discarding, rotated=True)
                    budget -= used
                    remaining = old.st_size - offset
                    if remaining:
                        return lines, {
                            'ino': old.st_ino, 'off': offset, 'discarding': discarding,
                            'pending': remaining, 'lag_bytes': remaining + current.st_size,
                        }, dropped
                else:
                    gap = True
                    dropped = cursor.get('pending', cursor.get('lag_bytes', 0))
                offset, discarding = 0, False
            elif current.st_size < offset:
                gap = True
                dropped = cursor.get('lag_bytes', 0)
                offset, discarding = 0, False

            new, offset, lost, discarding, _ = cls._read_from(
                path, current, offset, budget, discarding)
            lines.extend(new)
            return lines, {
                'ino': current.st_ino, 'off': offset, 'discarding': discarding,
                'lag_bytes': current.st_size - offset, 'gap': gap,
            }, dropped + lost
        except OSError:
            return [], None, 0

    # ------------------------------------------------------------------ #
    # Ingest
    # ------------------------------------------------------------------ #

    @classmethod
    def rollup(cls, lines):
        """Lines → ``{(level, bucket): acc}`` plus an unparsable count."""
        out = {}
        bad = 0
        for line in lines:
            line = line.strip()
            if not line:
                continue
            rec = parse_line(line)
            if rec is None:
                bad += 1
                continue
            for level in ('minute', 'hour'):
                key = (level, _floor(rec['time'], level))
                acc = out.get(key)
                if acc is None:
                    acc = out[key] = _empty_acc()
                _add_line(acc, rec)
        return out, bad

    @classmethod
    def _merge_into_db(cls, app_id, rolled):
        from app.models.app_request_metric import AppRequestMetric

        if not rolled:
            return 0
        buckets = {b for (_l, b) in rolled}
        existing = {
            (row.level, row.bucket): row
            for row in AppRequestMetric.query.filter(
                AppRequestMetric.app_id == app_id,
                AppRequestMetric.bucket.in_(buckets)).all()
        }
        for (level, bucket), acc in rolled.items():
            row = existing.get((level, bucket))
            if row is None:
                row = AppRequestMetric(app_id=app_id, level=level, bucket=bucket)
                for key in _COUNTERS:
                    setattr(row, key, 0)
                row.latency_sum_ms = 0.0
                db.session.add(row)
            for key in _COUNTERS:
                setattr(row, key, int(getattr(row, key) or 0) + acc[key])
            row.latency_sum_ms = float(row.latency_sum_ms or 0) + acc['latency_sum_ms']
            _merge_distributions(acc, row.get_distributions())
            row.set_distributions({key: acc[key] for key in ('hist', 'upstream', 'groups')})
        return len(rolled)

    @classmethod
    def prune(cls, now=None):
        from app.models.app_request_metric import AppRequestMetric

        now = now or datetime.utcnow()
        pruned = AppRequestMetric.query.filter(
            AppRequestMetric.level == 'minute',
            AppRequestMetric.bucket < now - timedelta(hours=MINUTE_RETENTION_HOURS),
        ).delete(synchronize_session=False)
        pruned += AppRequestMetric.query.filter(
            AppRequestMetric.level == 'hour',
            AppRequestMetric.bucket < now - timedelta(days=HOUR_RETENTION_DAYS),
        ).delete(synchronize_session=False)
        return int(pruned or 0)

    @classmethod
    def sample(cls, log_dir=None, now=None):
        """One tick: read every live app's new log lines, roll up, prune."""
        from app.models.application import Application
        from app.models.system_settings import SystemSettings
        from app.services.nginx_service import NginxService

        log_dir = log_dir or NginxService.LOG_DIR
        now = now or datetime.utcnow()
        cursors = SystemSettings.get(CURSOR_SETTING_KEY) or {}
        if not isinstance(cursors, dict):
            cursors = {}
        new_cursors = {}
        stats = {'apps': 0, 'lines': 0, 'unparsed': 0, 'rows': 0,
                 'skipped_bytes': 0, 'lag_bytes': 0}

        for app_row in Application.query_active().all():
            path = os.path.join(log_dir, f'{app_row.name}.access.log')
            previous = cursors.get(path) or {}
            lines, cursor, skipped = cls.read_new_lines(path, previous)
            if cursor is None:
                if previous:
                    new_cursors[path] = {**previous, 'unavailable': True}
                continue
            rolled, bad = cls.rollup(lines)
            _record_coverage(cursor, previous, app_row.id, now, rolled, skipped, bad)
            new_cursors[path] = cursor
            stats['apps'] += 1
            stats['skipped_bytes'] += skipped
            stats['lag_bytes'] += cursor['lag_bytes']
            stats['lines'] += len(lines)
            stats['unparsed'] += bad
            stats['rows'] += cls._merge_into_db(app_row.id, rolled)

        stats['pruned'] = cls.prune(now)
        # Only live apps' cursors are kept, so a deleted app's entry goes too.
        if new_cursors != cursors:
            SystemSettings.set(CURSOR_SETTING_KEY, new_cursors, value_type='json',
                               description='Request-metrics log offsets')
        db.session.commit()
        if stats['skipped_bytes']:
            logger.warning('request metrics dropped at least %d bytes', stats['skipped_bytes'])
        return stats

    # ------------------------------------------------------------------ #
    # Read side
    # ------------------------------------------------------------------ #

    @staticmethod
    def live_app(app_id):
        """The live (not soft-deleted) application, or None."""
        from app.models.application import Application
        return Application.query_active().filter_by(id=app_id).first()

    @classmethod
    def series(cls, app_id, period='24h', now=None, *, activations=None):
        """Series plus observed totals. Only covered, idle intervals are zero.

        Hit ratio counts STALE/UPDATING as served from cache and leaves BYPASS
        out: a bypassed request was never cacheable.
        """
        from app.models.app_request_metric import AppRequestMetric

        if period not in PERIODS:
            from app.exceptions import ValidationError
            raise ValidationError(f'period must be one of {", ".join(PERIODS)}')
        level, span = PERIODS[period]
        now = now or datetime.utcnow()
        step = timedelta(hours=1) if level == 'hour' else timedelta(minutes=1)
        cursor = _app_cursor(int(app_id))
        # A healthy once-per-minute sampler can still be in the preceding
        # minute. End at the last observed instant instead of fabricating
        # a fresh gap on every clock rollover. Stalls remain visible.
        as_of = now
        if cursor.get('last_sample_at') and not cursor.get('unavailable') and not cursor.get('lag_bytes'):
            sampled = datetime.fromisoformat(cursor['last_sample_at'])
            if timedelta(0) <= now - sampled < timedelta(minutes=1):
                as_of = sampled
        end = _floor(as_of, level)
        start = end - span + step

        rows = {
            row.bucket: row
            for row in AppRequestMetric.query.filter(
                AppRequestMetric.app_id == int(app_id),
                AppRequestMetric.level == level,
                AppRequestMetric.bucket >= start,
                AppRequestMetric.bucket <= end).all()
        }

        totals = _empty_acc()
        coverage, point_state = _coverage(cursor, start, end, level, now)
        points = []
        at = start
        while at <= end:
            row = rows.get(at)
            state = point_state(at, row is not None)
            point = {'t': at.replace(tzinfo=timezone.utc).isoformat(), 'coverage': state}
            for key in ('requests', 'status_4xx', 'status_5xx', 'timed_requests'):
                point[key] = int(getattr(row, key) or 0) if row else (0 if state == 'complete' else None)
            point.update(p95_ms=None, upstream_p95_ms=None)
            points.append(point)
            if row:
                for key in _COUNTERS:
                    totals[key] += int(getattr(row, key) or 0)
                totals['latency_sum_ms'] += float(row.latency_sum_ms or 0)
                dist = _empty_acc()
                _merge_distributions(dist, row.get_distributions())
                point['p95_ms'] = percentile(dist['hist'], 0.95)
                point['upstream_p95_ms'] = percentile(dist['upstream'], 0.95)
                _merge_distributions(totals, dist)
            at += step

        states = {p['coverage'] for p in points}
        coverage['state'] = ('complete' if states == {'complete'} else
                             'unknown' if states == {'unknown'} else 'partial')
        groups = totals['groups']
        protection = {k: sum(group[k] for group in groups.values()) for k in _DECISIONS}
        protection['groups'] = groups
        cached = totals['cache_hit'] + totals['cache_stale']
        cacheable = cached + totals['cache_miss']
        timed = totals['timed_requests']
        summary = {k: totals[k] for k in _COUNTERS}
        summary.update({
            'error_rate': (totals['status_5xx'] / totals['requests']
                           if totals['requests'] else None),
            'avg_ms': totals['latency_sum_ms'] / timed if timed else None,
            'p50_ms': percentile(totals['hist'], 0.50),
            'p95_ms': percentile(totals['hist'], 0.95),
            'p99_ms': percentile(totals['hist'], 0.99),
            'upstream_requests': sum(totals['upstream']),
            'upstream_p95_ms': percentile(totals['upstream'], 0.95),
            'protection': protection,
            'cache_hit_ratio': cached / cacheable if cacheable else None,
        })
        result = {'app_id': int(app_id), 'period': period, 'level': level,
                  'points': points, 'summary': summary, 'coverage': coverage}
        if period == '1h' and activations:
            result['policy_windows'] = _policy_windows(activations, rows, start, end, point_state)
        return result
