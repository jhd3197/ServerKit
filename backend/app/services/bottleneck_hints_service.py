"""Name an app's likely bottleneck from what the panel measures.

A rule-based doctor, no AI: it reads the app's request metrics, its
container's CPU, and, for a PostgreSQL / MySQL it reaches through
``fromService``, that database's CPU and top queries. Each hint names
the component that fits the signal, links to where it is set up, and states
that component's failure mode. Nothing is ever added automatically.

Each hint carries ``id`` + ``params`` (the numbers) for a translated UI, and
English ``signal`` / ``hint`` / ``failure_mode`` text for API and CLI callers.

Rules (CPU and p95 in the current minute, other signals over 24 h):

  slow + app busy + database idle  → page cache (micro-cache) or a bigger box
  slow + database busy + one query dominates → a cache, or an index
  5xx inside a deploy window        → A/B slot deploys
  micro-cache on, low hit ratio     → the pages vary too much, or the TTL is short

Not covered, deliberately: "large static share of bytes" and "slow POST
endpoints" need per-path and per-method data that the rollups do not keep.
"""
from datetime import datetime, timedelta
from math import isfinite
from typing import Dict, List, Optional

SLOW_P95_MS = 1000
BUSY_CPU_PERCENT = 80
IDLE_CPU_PERCENT = 20
DOMINANT_QUERY_SHARE = 0.5
MIN_REQUESTS = 100
LOW_HIT_RATIO = 0.3
DEPLOY_WINDOW = timedelta(minutes=5)


def _cpu_samples(apps):
    """Resolve names against running containers and take one shared CPU snapshot."""
    from app.exceptions import DependencyUnavailableError
    from app.services.docker_service import DockerService
    try:
        running = DockerService.list_containers(all_containers=False)
    except DependencyUnavailableError:
        return {}
    available = {key for c in running for key in (c['id'], c['name']) if key}
    resolved = {}
    for app in apps:
        if getattr(app, 'server_id', None):
            continue
        container = getattr(app, 'container_id', None) or ''
        for name in (container, container[:12], app.name, f'serverkit-app-{app.id}'):
            if name in available:
                resolved[app.name] = name
                break
    snapshot = DockerService.get_containers_stats(list(resolved.values()))
    samples = {}
    for name, key in resolved.items():
        raw = str(snapshot.get(key, {}).get('CPUPerc', '')).rstrip('%')
        try:
            cpu = float(raw)
        except ValueError:
            continue
        if isfinite(cpu) and cpu >= 0:
            samples[name] = cpu
    return samples


class BottleneckHintsService:
    # Seams (tests replace these).
    cpu_samples = staticmethod(_cpu_samples)

    @staticmethod
    def _metrics(app) -> Dict:
        from app.services.request_metrics_service import RequestMetricsService
        return RequestMetricsService.series(app.id, '24h')

    @staticmethod
    def _databases(app) -> List:
        """SQL engines this app reaches through fromService."""
        from app.models import EnvironmentVariable
        from app.services.env_reference_service import EnvReferenceResolver
        from app.services.service_connection_service import _template_for
        from app.services.template_service import TemplateService

        found = {}
        for ev in EnvironmentVariable.query.filter_by(application_id=app.id).all():
            ref = ev.get_reference() if ev.value_from else None
            if not ref or ref.get('kind') != 'service':
                continue
            sibling = EnvReferenceResolver.find_sibling_app(app, ref.get('service'))
            if sibling is None:
                continue
            engine = TemplateService.engine_metadata(_template_for(sibling) or {}) or {}
            if engine.get('protocol') in ('postgresql', 'mysql'):
                found[sibling.id] = (sibling, engine)
        return list(found.values())

    @staticmethod
    def _top_query_share(db_app, engine) -> Optional[float]:
        from app.services.db_insights_service import DbInsightsService
        from app.services.service_connection_service import ServiceConnectionService
        props = (ServiceConnectionService.spec(db_app) or {}).get('properties', {})
        target = {'engine': engine['protocol'], 'container': db_app.name,
                  'user': props.get('username') or engine.get('admin_user'),
                  'password': props.get('password'),
                  'database': props.get('database') or None}
        insights = DbInsightsService.insights(target)
        queries = insights.get('top_queries') or []
        total = sum(q.get('total_ms') or 0 for q in queries)
        return (queries[0].get('total_ms') or 0) / total if total else None

    @staticmethod
    def _deploy_windows(app, since) -> List:
        from app.models.deployment import Deployment
        rows = Deployment.query.filter(Deployment.app_id == app.id,
                                       Deployment.created_at >= since).all()
        return [(d.deploy_started_at or d.created_at,
                 (d.deploy_completed_at or d.deploy_started_at or d.created_at) + DEPLOY_WINDOW)
                for d in rows]

    # ------------------------------------------------------------------

    @staticmethod
    def _crash_loop(app) -> Dict:
        from app.services.crash_loop_service import CrashLoopService
        return CrashLoopService.state_for(app)

    @classmethod
    def hints(cls, app, now: Optional[datetime] = None) -> List[Dict]:
        now = now or datetime.utcnow()
        hints: List[Dict] = []
        loop = cls._crash_loop(app)
        if loop.get('looping'):
            # Before any traffic rule: a crashing app has no meaningful p95.
            hints.append({
                'id': 'crash_loop',
                'params': {'restarts': loop.get('restarts_in_window') or 0},
                'signal': f"{loop.get('restarts_in_window') or 0} restarts in the last 10 minutes",
                'hint': 'The app keeps crashing and Docker keeps restarting it. Read its '
                        'logs from just before a restart; no cache or database change helps '
                        'until it stays up.',
                'action': {'label': 'Logs', 'target': 'logs'},
                'failure_mode': 'A restart policy hides a crash: the app looks running '
                                'between crashes.',
            })
        metrics = cls._metrics(app)
        summary = metrics.get('summary') or {}
        coverage = metrics.get('coverage') or {}
        if (coverage.get('state') != 'complete' or coverage.get('stale')
                or (summary.get('requests') or 0) < MIN_REQUESTS):
            return hints

        points = metrics.get('points') or []
        recent = points[-1] if points else {}
        p95 = recent.get('p95_ms')
        if (recent.get('coverage') == 'complete'
                and recent.get('t', '')[:16] == now.isoformat()[:16]
                and (recent.get('timed_requests') or 0) >= MIN_REQUESTS
                and p95 is not None and p95 >= SLOW_P95_MS):
            databases = cls._databases(app)
            samples = cls.cpu_samples([app] + [item for item, _ in databases])
            app_cpu = samples.get(app.name)
            missing = [item.name for item, _ in databases if item.name not in samples]
            if missing:
                hints.append({
                    'id': 'database_cpu_missing',
                    'params': {'databases': ', '.join(missing)},
                    'signal': f"CPU data unavailable for {', '.join(missing)}.",
                    'hint': 'Check container metrics before choosing a cache or resizing the service.',
                    'action': None,
                    'failure_mode': 'The database could still be busy.',
                })
            if (app_cpu is not None and app_cpu >= BUSY_CPU_PERCENT and not missing
                    and all(samples[item.name] <= IDLE_CPU_PERCENT for item, _ in databases)):
                hints.append({
                    'id': 'app_bound',
                    'params': {'p95_ms': round(p95), 'cpu': round(app_cpu),
                               'database_sampled': bool(databases)},
                    'signal': f'This minute, p95 is {p95:.0f} ms and app CPU is {app_cpu:.0f}%.',
                    'hint': 'Check CPU usage under load. Caching public pages may reduce app work.',
                    'action': {'label': 'Micro-cache', 'target': 'settings/cache'},
                    'failure_mode': 'A cached page can be stale for up to its lifetime.',
                })
            for db_app, engine in databases:
                cpu = samples.get(db_app.name)
                if cpu is None or cpu < BUSY_CPU_PERCENT:
                    continue
                share = cls._top_query_share(db_app, engine)
                repeated = share is not None and share >= DOMINANT_QUERY_SHARE
                hints.append({
                    'id': 'database_bound',
                    'params': {'p95_ms': round(p95), 'cpu': round(cpu), 'database': db_app.name,
                               'share': round(share * 100) if repeated else None},
                    'signal': (f'This minute, p95 is {p95:.0f} ms and {db_app.name} CPU is {cpu:.0f}%.'
                               + (f' One query accounts for {share:.0%} of reported query time.'
                                  if repeated else '')),
                    'hint': ('Inspect the dominant query for a missing index or cache its result.'
                             if repeated else 'Check the top queries for missing indexes.'),
                    'action': {'label': 'Attach cache', 'target': 'overview#attachments'},
                    'failure_mode': 'Cached data can be stale; invalidate on write.',
                })

        spikes = [p for p in points if (p.get('status_5xx') or 0) > 0]
        if spikes:
            windows = cls._deploy_windows(app, now - timedelta(hours=24))
            during = [p for p in spikes if any(
                start <= datetime.fromisoformat(p['t'].replace('Z', '+00:00')).replace(tzinfo=None) <= end
                for start, end in windows)]
            if during:
                errors = sum(p['status_5xx'] for p in during)
                hints.append({
                    'id': 'deploy_errors',
                    'params': {'errors': errors},
                    'signal': f'{errors} server errors during deploys in the last 24 h',
                    'hint': 'Check deploy logs for a restart gap. Slot deploys keep the old '
                            'copy serving until the new one passes its health check.',
                    'action': None,
                    'failure_mode': 'Two copies run briefly during the switch; a migration '
                                    'must work with both.',
                })

        ratio = summary.get('cache_hit_ratio')
        cacheable = sum(summary.get(key, 0) for key in ('cache_hit', 'cache_stale', 'cache_miss'))
        if (getattr(app, 'micro_cache_enabled', False) and cacheable >= MIN_REQUESTS
                and ratio is not None and ratio < LOW_HIT_RATIO):
            hints.append({
                'id': 'low_hit_ratio',
                'params': {'ratio': round(ratio * 100)},
                'signal': f'micro-cache hit ratio {ratio:.0%}',
                'hint': 'Most cacheable requests miss. The pages may vary per visitor '
                        '(cookies, query strings bypass the cache), or the lifetime is '
                        'too short for the traffic.',
                'action': {'label': 'Micro-cache', 'target': 'settings/cache'},
                'failure_mode': 'A longer lifetime serves older pages.',
            })
        return hints
