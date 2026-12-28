"""No read route hands one workspace's data to an account outside it.

GHSA-86r4-whpw-5qjq, GHSA-qcjj-hf95-6rgw and GHSA-886x-9wmh-crj3 were the same
mistake on different routes: a GET that asks for a sign-in, then answers with
every workspace's rows. test_route_authz_sweep.py only fires mutating routes, so
nothing caught them.

This sweep plants a marker in one row of everything a workspace owns, signs in
as a viewer who belongs to no workspace, and calls every GET route with the ids
of those rows. The marker must never come back. A new list route that forgets
its filter fails here without anyone writing a test for it.
"""
import json
import socket

import psutil
import pytest
from werkzeug.routing import IntegerConverter

from factories import headers_for, make_application, make_server, make_user, make_workspace

MARKER = 'zq-canary-7f3a'


@pytest.fixture
def offline(monkeypatch, fake_subprocess):
    """The marker is only in the database, so the routes may read nothing else:
    no commands and no network. Also keeps the sweep to seconds."""
    def no_network(*args, **kwargs):
        raise ConnectionRefusedError('no network in this test')

    fake_subprocess.script([], raises=FileNotFoundError)
    monkeypatch.setattr(socket.socket, 'connect', no_network)
    monkeypatch.setattr(socket, 'getaddrinfo', no_network)
    monkeypatch.setattr(psutil, 'cpu_percent',  # really sleeps for its interval
                        lambda interval=None, percpu=False: [0.0] if percpu else 0.0)


@pytest.fixture
def foreign(app, db_session):
    """One marked row of each kind in a workspace the caller is not in.
    Returns the id to use for each route parameter."""
    from app import db
    from app.models import SecretVault, WebhookEndpoint
    from app.models.agent_plugin import AgentPlugin, AgentPluginInstall
    from app.models.container_registry import ContainerRegistry
    from app.models.deployment_job import DeploymentJob
    from app.jobs.models import Job
    from app.models.domain import Domain
    from app.models.managed_database import ManagedDatabase
    from app.models.project import Project
    from app.models.server import ServerCommand
    from app.models.server_template import ServerTemplate, ServerTemplateAssignment
    from app.models.shared_resource import ResourceTag
    from app.services.telemetry_service import TelemetryService

    def add(row):
        db.session.add(row)
        db.session.commit()
        return row

    owner = make_user(db, 'canary_owner')
    ws = make_workspace(db, name=f'{MARKER}-ws', created_by=owner.id)
    server = make_server(db, name=f'{MARKER}-server', hostname=f'{MARKER}-host',
                         workspace_id=ws.id)
    service = make_application(db, name=f'{MARKER}-app', user_id=owner.id, workspace_id=ws.id)
    deleted = make_application(db, name=f'{MARKER}-deleted', user_id=owner.id, workspace_id=ws.id)
    deleted.soft_delete()
    db.session.commit()

    domain = add(Domain(name=f'{MARKER}.test', application_id=service.id))
    project = add(Project(name=f'{MARKER}-project', slug='canary-project', workspace_id=ws.id))

    vault = add(SecretVault(name=f'{MARKER}-vault', slug='canary-vault',
                            description=MARKER, workspace_id=ws.id))
    endpoint = add(WebhookEndpoint(name=f'{MARKER}-hook', slug='canary-hook', secret='s',
                                   forward_url=f'https://hooks.test/{MARKER}', workspace_id=ws.id))
    database = add(ManagedDatabase(engine='mysql', name=f'{MARKER}_db', host='localhost',
                                   workspace_id=ws.id))
    add(ContainerRegistry(name=f'{MARKER}-registry', registry_url=f'{MARKER}.test',
                          workspace_id=ws.id))
    add(ServerCommand(server_id=server.id, command_type='file:write',
                      command_data={'content': MARKER}, result={'data': MARKER}, status='completed'))
    add(ResourceTag(resource_type='server', resource_id=server.id, tag=MARKER))
    template = add(ServerTemplate(name='canary-template'))
    add(ServerTemplateAssignment(template_id=template.id, server_id=server.id))
    plugin = add(AgentPlugin(name='canary-plugin', display_name='Canary', version='1.0.0'))
    install = AgentPluginInstall(plugin_id=plugin.id, server_id=server.id)
    install.config = {'api_key': MARKER}
    add(install)
    job = Job(kind='canary.job', status=Job.STATUS_SUCCEEDED)
    job.set_payload({'value': MARKER})
    add(job)
    deployment = add(DeploymentJob(id='canary-deployment', kind='canary', app_id=service.id,
                                   requested_by=owner.id, error_message=MARKER))

    # Audit copy, an event of the workspace, and one no emitter gave an owner.
    events = [
        TelemetryService.emit('audit', 'audit.action_logged', message=MARKER, correlation_id='canary'),
        TelemetryService.emit('deployment', 'deployment.failed', message=MARKER,
                              workspace_id=ws.id, correlation_id='canary'),
        TelemetryService.emit('notification', 'notification.sent', message=MARKER,
                              correlation_id='canary'),
    ]
    return {
        'workspace_id': ws.id, 'project_id': project.id, 'domain_id': domain.id,
        'server_id': server.id, 'app_id': service.id,
        'application_id': service.id, 'vault_id': vault.id, 'endpoint_id': endpoint.id,
        'managed_id': database.id, 'template_id': template.id, 'plugin_id': plugin.id,
        'install_id': install.id, 'job_id': job.id, 'deployment_job_id': deployment.id,
        'event_id': events[1].id, 'correlation_id': 'canary',
    }


def _urls(app, ids):
    """Every GET route as (endpoint, url), using the marked rows' ids."""
    for rule in app.url_map.iter_rules():
        if 'GET' not in rule.methods or not rule.rule.startswith('/api/v1/'):
            continue
        values = dict(rule.defaults or {})
        for arg, converter in rule._converters.items():
            placeholder = 1 if isinstance(converter, IntegerConverter) else 'x'
            values[arg] = ids.get(arg, placeholder)
        _, url = rule.build(values)
        yield rule.endpoint, url
    # Answers an empty list, not 400, when it is given no query.
    yield 'search', f'/api/v1/search?q={MARKER[:6]}'


def _query(ids):
    # `q` is only part of the marker, so an echoed query does not count.
    return {'q': MARKER[:6], 'ids': ids['server_id'], 'resource_type': 'server',
            'resource_id': ids['server_id'], 'kind': 'grafana', 'page': 'servers'}


def _leaks(app, client, ids, headers):
    found = []
    for endpoint, url in _urls(app, ids):
        try:
            resp = client.get(url, headers=headers)
            if resp.status_code == 400:  # wants a query; aim it at the marked rows
                resp = client.get(url, headers=headers, query_string=_query(ids))
            leaked = resp.status_code == 200 and MARKER in resp.get_data(as_text=True)
        except Exception:
            continue  # a crashed view returned nothing to the caller
        if leaked:
            found.append(f'GET {url} ({endpoint})')
    return found


def test_no_read_route_leaks_another_workspace(app, client, db_session, foreign, offline):
    outsider = make_user(db_session, 'canary_outsider', role='viewer')
    leaks = _leaks(app, client, foreign, headers_for(outsider))
    assert not leaks, (
        "An account outside the workspace was shown its data:\n  " + '\n  '.join(sorted(leaks))
        + '\n\nFilter the rows with WorkspaceService.list_scope() / '
          'filter_accessible_servers(), or make the route admin-only.')


def test_the_sweep_can_see_the_marker(app, client, db_session, foreign, offline):
    """The control: an admin does see the planted rows, on the very lists the
    advisories named. Without it a broken fixture would pass the sweep."""
    headers = headers_for(make_user(db_session, 'canary_admin', role='admin'))
    for url in ('/api/v1/projects', '/api/v1/domains', '/api/v1/vaults', '/api/v1/webhooks/endpoints', '/api/v1/telemetry/events',
                '/api/v1/databases/managed', '/api/v1/connections/registries',
                '/api/v1/servers', f'/api/v1/search?q={MARKER[:6]}',
                f"/api/v1/shared/tags?resource_type=server&resource_id={foreign['server_id']}",
                f"/api/v1/servers/{foreign['server_id']}/commands",
                f"/api/v1/agent-plugins/installs/{foreign['install_id']}",
                f"/api/v1/performance/jobs/{foreign['job_id']}", '/api/v1/recycle-bin',
                f"/api/v1/server-templates/{foreign['template_id']}/assignments"):
        resp = client.get(url, headers=headers)
        assert resp.status_code == 200 and MARKER in json.dumps(resp.get_json()), url
