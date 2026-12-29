"""Reads and small writes that used to show or hand over more than the caller's own.

Every test is one caller with no more than a read-only grant (or a plain
developer account) asking a route for something that belongs to somebody else.
"""
import json
import re
import socket

import pytest

from factories import (
    headers_for, make_application, make_server, make_user, make_workspace,
)


def _grant(db, user, app_row, role='viewer'):
    from app.services.resource_grant_service import ResourceGrantService
    ResourceGrantService.grant(user.id, 'application', app_row.id, role=role)


def _member(db, workspace_id, user, role):
    from app.models.workspace import WorkspaceMember
    db.session.add(WorkspaceMember(workspace_id=workspace_id, user_id=user.id, role=role))
    db.session.commit()


@pytest.fixture
def db(db_session):
    return db_session


@pytest.fixture
def owner(db):
    return make_user(db, 'the-owner')


@pytest.fixture
def shop(db, owner):
    ws = make_workspace(db, name='tenant-a', created_by=owner.id)
    return make_application(db, name='shop', user_id=owner.id, workspace_id=ws.id, port=8055)


@pytest.fixture
def stranger(db):
    return make_user(db, 'stranger', role='developer')


@pytest.fixture
def reader(db, shop):
    user = make_user(db, 'reader', role='viewer')
    _grant(db, user, shop)
    return user


@pytest.fixture
def admin(db):
    return make_user(db, 'boss', role='admin')


# --- cron ---------------------------------------------------------------------

def test_cron_list_is_the_callers_own_and_never_a_command(client, monkeypatch, shop, reader,
                                                          stranger, admin):
    from app.services.cron_service import CronService
    jobs = [
        {'id': 'host', 'name': 'dump', 'command': 'mysqldump -pS3cret all', 'schedule': '0 3 * * *'},
        {'id': 'own', 'name': 'queue', 'command': 'run --key S3cret', 'schedule': '* * * * *',
         'application_id': shop.id},
    ]
    monkeypatch.setattr(CronService, 'list_jobs', classmethod(
        lambda cls: {'success': True, 'jobs': [dict(j) for j in jobs], 'count': 2}))

    assert client.get('/api/v1/cron/jobs', headers=headers_for(stranger)).get_json()['jobs'] == []
    seen = client.get('/api/v1/cron/jobs', headers=headers_for(reader))
    assert [j['id'] for j in seen.get_json()['jobs']] == ['own']
    assert 'S3cret' not in seen.get_data(as_text=True)
    everything = client.get('/api/v1/cron/jobs', headers=headers_for(admin)).get_json()['jobs']
    assert [j['command'] for j in everything] == [j['command'] for j in jobs]


# --- services -----------------------------------------------------------------

def test_a_service_cannot_take_an_existing_vhost_or_folder(client, monkeypatch, tmp_path,
                                                           stranger, admin):
    from app import paths
    from app.services.nginx_service import NginxService
    sites, apps = tmp_path / 'sites', tmp_path / 'apps'
    sites.mkdir()
    (apps / 'leftover').mkdir(parents=True)
    (sites / 'legacy-site').write_text('server {}')
    monkeypatch.setattr(NginxService, 'SITES_AVAILABLE', str(sites))
    monkeypatch.setattr(paths, 'APPS_DIR', str(apps))

    def create(user, name):
        return client.post('/api/v1/apps', headers=headers_for(user),
                           json={'name': name, 'app_type': 'flask'}).status_code

    assert create(stranger, 'legacy-site') in (400, 409)
    assert create(stranger, 'leftover') in (400, 409)
    assert create(stranger, 'brand-new') == 201
    assert create(admin, 'legacy-site') == 201


def test_registry_of_another_workspace_is_refused(client, db, owner, shop, stranger):
    from app.models.container_registry import ContainerRegistry
    registry = ContainerRegistry(name='priv', provider='ghcr', username='bot',
                                 workspace_id=shop.workspace_id)
    registry.secret = 'tok'
    db.session.add(registry)
    db.session.commit()
    body = {'app_type': 'docker', 'docker_image': 'ghcr.io/o/private', 'registry_id': registry.id}
    assert client.post('/api/v1/apps', headers=headers_for(stranger),
                       json={'name': 'puller', **body}).status_code in (400, 404)


def test_port_of_another_service_or_of_the_host_is_refused(client, db, shop, stranger, admin):
    mine = make_application(db, name='mine', user_id=stranger.id, port=8056)

    def put(user, port):
        return client.put(f'/api/v1/apps/{mine.id}', headers=headers_for(user),
                          json={'port': port}).status_code

    assert put(stranger, shop.port) in (400, 409)
    assert put(stranger, 5432) in (400, 409)
    assert put(stranger, 8057) == 200
    assert put(admin, shop.port) == 200


def test_source_is_for_admins(client, db, stranger, admin):
    mine = make_application(db, name='mine', user_id=stranger.id, source='github')

    def put(user):
        return client.put(f'/api/v1/apps/{mine.id}', headers=headers_for(user),
                          json={'source': 'manual'}).status_code

    assert put(stranger) == 403
    assert put(admin) == 200


def test_sharing_does_not_list_accounts(client, db, shop, owner):
    unknown = make_user(db, 'unrelated')
    colleague = make_user(db, 'colleague')
    _member(db, shop.workspace_id, owner, 'owner')
    _member(db, shop.workspace_id, colleague, 'member')

    def share(user_id):
        return client.post(f'/api/v1/apps/{shop.id}/grants', headers=headers_for(owner),
                           json={'user_id': user_id, 'role': 'viewer'})

    refused = share(unknown.id)
    assert refused.status_code == 404
    assert refused.get_json()['error'] == share(999999).get_json()['error']
    assert share(colleague.id).status_code in (200, 201)


def test_adding_a_member_does_not_list_accounts(client, db, admin):
    boss_of_ws = make_user(db, 'ws-owner')
    ws = make_workspace(db, name='mine', created_by=boss_of_ws.id)
    _member(db, ws.id, boss_of_ws, 'owner')
    unrelated = make_user(db, 'unrelated')

    def add(user, user_id):
        return client.post(f'/api/v1/workspaces/{ws.id}/members', headers=headers_for(user),
                           json={'user_id': user_id, 'role': 'member'})

    refused = add(boss_of_ws, unrelated.id)
    assert refused.status_code == 404
    assert unrelated.email not in refused.get_data(as_text=True)
    assert add(admin, unrelated.id).status_code == 201


# --- build, deploy and install settings ---------------------------------------

def test_build_values_are_masked_for_a_reader(client, monkeypatch, shop, reader, owner):
    from app.services.build_service import BuildService
    monkeypatch.setattr(BuildService, 'get_app_build_config', classmethod(
        lambda cls, app_id: {'env_vars': {'NPM_TOKEN': 'tok-123'}, 'build_args': {'K': 'arg-9'}}))
    url = f'/api/v1/builds/apps/{shop.id}/build-config'
    seen = client.get(url, headers=headers_for(reader)).get_data(as_text=True)
    assert 'NPM_TOKEN' in seen and 'tok-123' not in seen and 'arg-9' not in seen
    assert 'tok-123' in client.get(url, headers=headers_for(owner)).get_data(as_text=True)


def test_deploy_config_hides_the_token_from_a_reader(client, monkeypatch, shop, reader, owner):
    from app.services.git_service import GitService
    monkeypatch.setattr(GitService, 'get_app_config', classmethod(lambda cls, app_id: {
        'webhook_token': 'TOKCANARY', 'branch': 'main', 'pre_deploy_script': 'echo TOKCANARY',
        'repo_url': 'https://x-access-token:TOKCANARY@github.com/o/r.git'}))
    url = f'/api/v1/deploy/apps/{shop.id}/config'
    seen = client.get(url, headers=headers_for(reader))
    assert seen.status_code == 200 and 'TOKCANARY' not in seen.get_data(as_text=True)
    assert seen.get_json()['config']['repo_url'] == 'https://github.com/o/r.git'
    mine = client.get(url, headers=headers_for(owner)).get_json()['config']
    assert mine['webhook_token'] == 'TOKCANARY'


def _install_job(db, app_row, status='success'):
    from app.models.deployment_job import DeploymentJob
    job = DeploymentJob(id='j1', kind='template_install', status=status, app_id=app_row.id,
                        requested_by=app_row.user_id, trigger='manual')
    job.set_plan({'title': 'Install', 'variables': {'DB_PASSWORD': 'hunter2'},
                  'steps': [{'name': 'Write', 'type': 'file.write', 'path': '/x/.env',
                             'content': 'DB_PASSWORD=hunter2'}]})
    db.session.add(job)
    db.session.commit()
    return job


def test_install_plan_is_a_summary_for_a_reader(client, db, shop, reader, owner):
    _install_job(db, shop)
    url = '/api/v1/deployment-jobs/j1?plan=true'
    seen = client.get(url, headers=headers_for(reader))
    assert 'hunter2' not in seen.get_data(as_text=True)
    assert seen.get_json()['job']['plan'] == {
        'title': 'Install', 'steps': [{'name': 'Write', 'type': 'file.write'}]}
    assert 'hunter2' in client.get(url, headers=headers_for(owner)).get_data(as_text=True)


def test_a_finished_plan_keeps_no_answers(db, shop):
    job = _install_job(db, shop)
    job.drop_plan_secrets()
    assert 'hunter2' not in json.dumps(job.get_plan())
    assert job.get_plan()['steps'][0]['path'] == '/x/.env'


def test_backup_hooks_are_for_admins(client, db, shop, owner, admin):
    from app.services.backup_policy_service import BackupPolicyService
    policy = BackupPolicyService.get_or_create_policy('application', shop.id)
    policy.pre_backup_hook = 'pg_dump --password=hunter2'
    db.session.commit()
    url = f'/api/v1/apps/{shop.id}/backup-policy'
    seen = client.get(url, headers=headers_for(owner))
    assert seen.status_code == 200 and 'pre_backup_hook' not in seen.get_data(as_text=True)
    assert 'hunter2' in client.get(url, headers=headers_for(admin)).get_data(as_text=True)


def test_env_values_are_masked_for_a_reader_even_when_not_marked_secret(client, shop, reader, owner):
    from app.services.env_service import EnvService
    EnvService.set_env_var(shop.id, 'DATABASE_URL', 'postgres://u:hunter2@db/x', False, None, None)
    for path in ('env', 'env/DATABASE_URL', 'env/export', 'env?view=effective', 'env/history'):
        seen = client.get(f'/api/v1/apps/{shop.id}/{path}', headers=headers_for(reader))
        assert seen.status_code == 200, path
        assert 'hunter2' not in seen.get_data(as_text=True), path
    for path in ('env', 'env/DATABASE_URL', 'env/export', 'env?mask=true'):
        assert 'hunter2' in client.get(f'/api/v1/apps/{shop.id}/{path}',
                                       headers=headers_for(owner)).get_data(as_text=True), path


# --- git webhooks -------------------------------------------------------------

def _webhook(db, app_id=None, name='hook'):
    from app.models import GitWebhook
    hook = GitWebhook(name=name, source='github', local_repo_name=name, app_id=app_id,
                      source_repo_url='https://bot:TOKCANARY@github.com/o/r.git',
                      webhook_token=f'TOKCANARY{name}', pre_deploy_script='echo TOKCANARY',
                      secret='s')
    db.session.add(hook)
    db.session.commit()
    return hook


def test_git_webhooks_show_only_what_the_caller_may_use(client, db, shop, reader, owner,
                                                        stranger, admin):
    linked = _webhook(db, shop.id, 'linked')
    loose = _webhook(db, None, 'loose')

    def names(user):
        rows = client.get('/api/v1/git/webhooks', headers=headers_for(user)).get_json()
        return sorted(w['name'] for w in rows['webhooks'])

    assert names(stranger) == []
    assert names(reader) == ['linked']
    assert names(admin) == ['linked', 'loose']
    for path in ('', f'/{linked.id}'):
        seen = client.get(f'/api/v1/git/webhooks{path}', headers=headers_for(reader))
        assert seen.status_code == 200 and 'TOKCANARY' not in seen.get_data(as_text=True)
    assert client.get(f'/api/v1/git/webhooks/{loose.id}',
                      headers=headers_for(owner)).status_code == 404
    assert 'TOKCANARY' in client.get(f'/api/v1/git/webhooks/{linked.id}',
                                     headers=headers_for(owner)).get_data(as_text=True)


# --- lists that crossed tenants -----------------------------------------------

def test_status_and_engine_lists_are_the_callers_own(client, monkeypatch, shop, stranger, reader):
    from app.services import database_engine_service as engines
    monkeypatch.setattr(engines, 'installed_template', lambda *a, **k: {
        'id': 'postgresql', 'name': 'PG', 'engine': {'port_var': 'P'}})
    monkeypatch.setattr(engines.TemplateService, 'engine_metadata',
                        classmethod(lambda *a, **k: {'port_var': 'P'}))
    for path in ('/api/v1/databases/engines?live=false', '/api/v1/status/apps'):
        assert 'shop' not in client.get(path, headers=headers_for(stranger)).get_data(as_text=True)
    assert 'shop' in client.get('/api/v1/databases/engines?live=false',
                                headers=headers_for(reader)).get_data(as_text=True)


def test_docker_lists_leave_out_other_tenants(client, db, monkeypatch, shop, stranger, admin):
    from app.services.docker_service import DockerService
    make_application(db, name='mine', user_id=stranger.id, container_id='b' * 64)
    shop.container_id = 'a' * 64
    db.session.commit()
    monkeypatch.setattr(DockerService, 'list_containers', staticmethod(
        lambda all_containers=True: [
            {'id': 'a' * 12, 'name': 'shop'}, {'id': 'b' * 12, 'name': 'mine'}]))
    monkeypatch.setattr(DockerService, 'list_compose_containers', classmethod(
        lambda cls, all_containers=False: [
            {'id': 'a' * 64, 'name': 'shop'}, {'id': 'b' * 64, 'name': 'mine'}]))

    def names(user):
        rows = client.get('/api/v1/docker/containers', headers=headers_for(user)).get_json()
        return [c['name'] for c in rows['containers']]

    assert names(stranger) == ['mine']
    assert names(admin) == ['shop', 'mine']
    assert client.get('/api/v1/docker/info', headers=headers_for(stranger)).status_code == 403
    assert client.get(f"/api/v1/docker/containers/{'a' * 12}/stats",
                      headers=headers_for(stranger)).status_code == 404


def test_docker_lists_honour_the_docker_permission(client, db):
    user = make_user(db, 'no-docker', role='viewer')
    user.set_permissions({'docker': {'read': False, 'write': False}})
    db.session.commit()
    for path in ('containers', 'images', 'networks', 'volumes'):
        assert client.get(f'/api/v1/docker/{path}',
                          headers=headers_for(user)).status_code == 403, path


@pytest.mark.parametrize('ref', ['--format={{json .}}', 'a b', '../x'])
def test_docker_stats_takes_container_names_only(client, monkeypatch, admin, ref):
    from app.services.docker_service import DockerService
    monkeypatch.setattr(DockerService, 'get_containers_stats',
                        staticmethod(lambda ids: pytest.fail(f'asked docker for {ids}')))
    response = client.post('/api/v1/docker/containers/stats', headers=headers_for(admin),
                           json={'ids': [ref]})
    assert response.status_code == 400


def test_a_port_does_not_name_its_foreign_holder(client, shop, stranger, admin):
    url = f'/api/v1/ports/check?port={shop.port}'
    seen = client.get(url, headers=headers_for(stranger))
    assert seen.status_code == 200 and 'shop' not in seen.get_data(as_text=True)
    assert 'shop' in client.get(url, headers=headers_for(admin)).get_data(as_text=True)


# --- host-wide reads ----------------------------------------------------------

@pytest.mark.parametrize('path', [
    '/api/v1/ssl/health/internal.example', '/api/v1/ssl/expiry-alerts',
    '/api/v1/security/events', '/api/v1/security/fim',
    '/api/v1/ddns/hosts', '/api/v1/dns/changes', '/api/v1/dns/provider-records?config_id=1&zone_id=z',
    '/api/v1/dns-cutover/snapshots', '/api/v1/queue/stats',
])
def test_host_wide_reads_are_for_admins(client, stranger, path):
    assert client.get(path, headers=headers_for(stranger)).status_code == 403


def test_dns_rows_are_for_admins_or_the_service_they_serve(client, db, shop, reader, stranger, admin):
    from app.models.dns_zone import DNSRecord, DNSZone
    from app.models.managed_dns_record import ManagedDnsRecord
    zone = DNSZone(domain='tenant.test', provider='manual')
    db.session.add(zone)
    db.session.flush()
    db.session.add(DNSRecord(zone_id=zone.id, record_type='TXT', name='@', content='v=canary'))
    for name, app_id in (('shop.tenant.test', shop.id), ('panel.tenant.test', None)):
        db.session.add(ManagedDnsRecord(provider='cloudflare', provider_zone_id='z1', record_type='A',
                                        name=name, content='10.0.0.9', app_id=app_id))
    db.session.commit()

    def managed(user):
        body = client.get('/api/v1/dns/managed', headers=headers_for(user)).get_json()
        rows = body.get('records') if isinstance(body, dict) else body
        return sorted(r['name'] for r in rows)

    assert managed(stranger) == []
    assert managed(reader) == ['shop.tenant.test']
    assert len(managed(admin)) == 2
    assert client.get('/api/v1/dns/', headers=headers_for(stranger)).get_json()['zones'] == []
    assert client.get('/api/v1/dns/portfolio',
                      headers=headers_for(stranger)).get_json()['domains'] == []
    for path in ('', '/records', '/export', '/mirror'):
        assert client.get(f'/api/v1/dns/{zone.id}{path}',
                          headers=headers_for(stranger)).status_code == 403, path
    assert client.get(f'/api/v1/dns/{zone.id}/records',
                      headers=headers_for(admin)).status_code == 200


@pytest.mark.parametrize('domain,kind', [
    ('-f/etc/shadow', 'A'), ('example.com', '-f'), ('example.com', 'AXFR'),
    ('a.com +trace', 'A'), ('@10.0.0.1', 'A'), ('', 'A'),
])
def test_a_dns_lookup_cannot_carry_an_option(app, monkeypatch, domain, kind):
    import subprocess
    from app.exceptions import ValidationError
    from app.services.dns_zone_service import DNSZoneService
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: pytest.fail(f'ran {a}'))
    with pytest.raises(ValidationError):
        DNSZoneService.check_propagation(domain, kind)


def test_a_dns_lookup_still_runs(app, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from app.services.dns_zone_service import DNSZoneService
    ran = []
    monkeypatch.setattr(subprocess, 'run', lambda argv, **k: ran.append(argv) or SimpleNamespace(
        returncode=0, stdout='1.2.3.4\n', stderr=''))
    DNSZoneService.check_propagation('_dmarc.example.com.', 'txt')
    assert ran and all('_dmarc.example.com' in argv and 'TXT' in argv for argv in ran)


def test_dns_verify_answers_400_for_an_option(client, stranger):
    response = client.post('/api/v1/dns-cutover/verify', headers=headers_for(stranger),
                           json={'domain': '-f/etc/shadow'})
    assert response.status_code == 400


def test_managed_database_users_follow_the_database(client, db, monkeypatch, owner, stranger):
    from app.models.managed_database import ManagedDatabase
    from app.services.managed_db_user_service import ManagedDbUserService
    ws = make_workspace(db, name='tenant-b', created_by=owner.id)
    row = ManagedDatabase(engine='mysql', name='shop', host='localhost', workspace_id=ws.id)
    db.session.add(row)
    db.session.commit()
    monkeypatch.setattr(ManagedDbUserService, '_exec_sql', classmethod(
        lambda *a: {'success': True, 'output': 'User\nbank_rw\n', 'error': None}))
    seen = client.get(f'/api/v1/managed-databases/{row.id}/users', headers=headers_for(stranger))
    assert seen.status_code == 404


def test_private_slug_lookup_is_for_people_with_access(client, db, shop, stranger, reader):
    shop.private_slug, shop.private_url_enabled = 'demo', True
    db.session.commit()
    assert client.get('/api/v1/apps/p/demo', headers=headers_for(stranger)).status_code == 404
    assert client.get('/api/v1/apps/p/demo', headers=headers_for(reader)).status_code == 200


def test_suggested_subdomain_does_not_name_a_foreign_service(client, shop, stranger):
    seen = client.get(f'/api/v1/domains/suggest-subdomain?application_id={shop.id}',
                      headers=headers_for(stranger))
    assert 'shop' not in seen.get_data(as_text=True)
    assert seen.status_code == 404


def test_list_queries_cannot_compare_hidden_columns(app):
    from app.models import User
    from app.models.server import Server
    from app.api._query import QueryParseError, parse_filter, parse_orderby
    for model in (User, Server):
        hidden = [c.name for c in model.__table__.columns
                  if re.search('secret|hash|token', c.name)]
        assert hidden, model
        for name in hidden:
            for expression in (f"{name} eq 'x'", f"startswith({name},'a')", f"{name} gt 'a'"):
                with pytest.raises(QueryParseError):
                    parse_filter(expression, model)
            with pytest.raises(QueryParseError):
                parse_orderby(name, model)
    assert parse_filter("startswith(name,'a')", Server) is not None
    assert parse_orderby('name desc', Server)


# --- monitors and the public status page ---------------------------------------

def _monitor(db, **fields):
    from app.models.status_page import StatusComponent
    row = StatusComponent(**{'name': 'billing', 'check_target': 'http://10.0.0.5/?key=zqsecret',
                             'check_type': 'keyword', 'keyword': 'zqsecret', 'retries': 0, **fields})
    db.session.add(row)
    db.session.commit()
    return row


def test_monitor_targets_are_for_people_who_can_edit_them(client, db, stranger, admin):
    from app.models.status_page import HealthCheck
    monitor = _monitor(db)
    db.session.add(HealthCheck(component_id=monitor.id, status='down', error='zqsecret refused'))
    db.session.commit()
    for path in ('', f'/{monitor.id}', f'/{monitor.id}/history'):
        seen = client.get(f'/api/v1/monitors{path}', headers=headers_for(stranger))
        assert seen.status_code == 200 and 'zqsecret' not in seen.get_data(as_text=True), path
        assert 'zqsecret' in client.get(f'/api/v1/monitors{path}',
                                        headers=headers_for(admin)).get_data(as_text=True), path


def test_monitors_honour_the_monitoring_permission(client, db):
    user = make_user(db, 'no-monitoring', role='viewer')
    user.set_permissions({'monitoring': {'read': False, 'write': False}})
    db.session.commit()
    for path in ('', '/stats', '/incidents'):
        assert client.get(f'/api/v1/monitors{path}',
                          headers=headers_for(user)).status_code == 403, path


def test_an_automatic_incident_keeps_the_probe_error_private(app, db):
    from app.models.status_page import HealthCheck, StatusIncident
    from app.services.monitor_service import MonitorService
    error = "HTTPConnectionPool(host='10.0.0.5', port=80): refused /?key=zqsecret"
    monitor = _monitor(db)
    MonitorService._record(monitor, {'status': 'down', 'error': error})
    incident = StatusIncident.query.filter_by(component_id=monitor.id).one()
    assert incident.body == StatusIncident.AUTO_BODY
    assert HealthCheck.query.filter_by(component_id=monitor.id).one().error == error

    # A row written before the change, and one an operator has rewritten since.
    incident.body = error
    db.session.commit()
    assert 'zqsecret' not in json.dumps(incident.to_dict())
    incident.body = 'We are moving to a new data center.'
    db.session.commit()
    assert incident.to_dict()['body'] == 'We are moving to a new data center.'


@pytest.mark.parametrize('fields', [
    {'check_type': 'ping', 'check_target': '-f'},
    {'check_type': 'http', 'check_target': 'file:///etc/passwd'},
    {'check_type': 'keyword', 'check_target': 'example.com', 'keyword': 'x'},
])
def test_a_monitor_target_must_fit_its_type(app, db, fields):
    from app.exceptions import ValidationError
    from app.services.monitor_service import MonitorService
    with pytest.raises(ValidationError):
        MonitorService.create({'name': 'm', **fields})
    monitor = _monitor(db)
    with pytest.raises(ValidationError):
        MonitorService.update(monitor.id, fields)
    assert MonitorService.create({'name': 'ok', 'check_target': 'https://example.com'}).id


# --- notifications ------------------------------------------------------------

def test_a_failed_telegram_test_does_not_return_the_bot_token(client, monkeypatch, stranger):
    from app.services.notification_service import NotificationService
    monkeypatch.setattr(NotificationService, 'get_config', classmethod(lambda cls: {
        'telegram': {'enabled': True, 'bot_token': '123:BOTCANARY', 'chat_id': '1'}}))

    def no_dns(*args, **kwargs):
        raise socket.gaierror('no dns')

    monkeypatch.setattr(socket, 'getaddrinfo', no_dns)
    client.put('/api/v1/notifications/preferences', headers=headers_for(stranger),
               json={'enabled': True, 'channels': ['telegram'], 'telegram_chat_id': '5'})
    seen = client.post('/api/v1/notifications/preferences/test', headers=headers_for(stranger))
    assert seen.status_code == 207
    assert 'BOTCANARY' not in seen.get_data(as_text=True)


# --- paired servers -----------------------------------------------------------

@pytest.fixture
def paired(db):
    """A server in a workspace with a read-only member and an owner."""
    boss = make_user(db, 'ws-boss')
    ws = make_workspace(db, name='fleet', created_by=boss.id)
    guest = make_user(db, 'ws-guest')
    _member(db, ws.id, boss, 'owner')
    _member(db, ws.id, guest, 'viewer')
    return make_server(db, name='paired', workspace_id=ws.id), boss, guest


def test_remote_lists_hide_commands_from_a_reader(client, monkeypatch, paired):
    from app.services.agent_registry import agent_registry
    server, boss, guest = paired
    rows = {
        'docker:container:list': [{'id': 'a', 'name': 'redis', 'Command': 'redis --requirepass hunter2',
                                   'labels': {'auth': 'hunter2'}}],
        'cron:list': {'jobs': [{'id': 'c', 'schedule': '* * * * *', 'command': 'dump -phunter2'}]},
    }
    monkeypatch.setattr(agent_registry, 'is_agent_connected', lambda *_: True)
    monkeypatch.setattr(agent_registry, 'send_command', lambda server_id, action, *a, **k: {
        'success': True, 'data': rows.get(action, rows['docker:container:list'])})
    for path in ('docker/containers', 'cron/jobs'):
        url = f'/api/v1/servers/{server.id}/{path}'
        seen = client.get(url, headers=headers_for(guest))
        assert seen.status_code == 200 and 'hunter2' not in seen.get_data(as_text=True), path
        assert 'hunter2' in client.get(url, headers=headers_for(boss)).get_data(as_text=True), path


def test_only_an_admin_changes_what_an_agent_may_do(client, db, paired, admin):
    server, boss, _ = paired
    server.permissions, server.allowed_ips = ['docker:container:read'], ['10.0.0.0/8']
    db.session.commit()
    url = f'/api/v1/servers/{server.id}'
    for body in ({'permissions': ['*']}, {'permission_profile': 'full_access'},
                 {'allowed_ips': []}):
        assert client.put(url, headers=headers_for(boss), json=body).status_code == 403, body
    assert client.put(f'{url}/allowed-ips', headers=headers_for(boss),
                      json={'allowed_ips': []}).status_code == 403
    same = {'name': 'renamed', 'permissions': ['docker:container:read'], 'allowed_ips': ['10.0.0.0/8']}
    assert client.put(url, headers=headers_for(boss), json=same).status_code == 200
    assert client.put(url, headers=headers_for(admin), json={'permissions': ['*']}).status_code == 200


def test_an_open_terminal_ends_with_the_access(client, db, monkeypatch, paired):
    from app.models.workspace import WorkspaceMember
    from app.services.terminal_service import TerminalService
    server, boss, _ = paired
    monkeypatch.setitem(TerminalService._sessions, 't1',
                        {'server_id': server.id, 'user_id': str(boss.id)})
    monkeypatch.setattr(TerminalService, 'send_input',
                        classmethod(lambda cls, **k: {'success': True}))

    def type_in():
        return client.post('/api/v1/servers/terminal/t1/input', headers=headers_for(boss),
                           json={'data': 'bHM='}).status_code

    assert type_in() == 200
    WorkspaceMember.query.filter_by(user_id=boss.id).delete()
    db.session.commit()
    assert type_in() == 404


# --- vaults, webhook endpoints, queues -----------------------------------------

def test_a_workspace_viewer_creates_nothing(client, paired):
    server, boss, guest = paired
    for user, expected in ((guest, 403), (boss, 201)):
        headers = {**headers_for(user), 'X-Workspace-Id': str(server.workspace_id)}
        for path, body in (('vaults', {'name': 'v1', 'workspace_id': server.workspace_id}),
                           ('vaults', {'name': 'v2'}),
                           ('webhooks/endpoints', {'name': 'ep'})):
            response = client.post(f'/api/v1/{path}', headers=headers, json=body)
            assert response.status_code == expected, (path, body, response.get_json())


@pytest.mark.parametrize('asked,kept', [(3000, 20), (-5, 0), (3, 3)])
def test_webhook_retries_have_a_limit(app, db, monkeypatch, asked, kept):
    from types import SimpleNamespace
    from app.models import WebhookEndpoint
    from app.services import webhook_gateway_service as gateway
    service = gateway.WebhookGatewayService
    row = service.create_endpoint('ep', forward_url='https://example.com', retry_count=asked)
    assert row['retry_count'] == kept
    assert service.update_endpoint(row['id'], retry_count=asked)['retry_count'] == kept

    # A row saved before the limit existed.
    endpoint = db.session.get(WebhookEndpoint, row['id'])
    endpoint.retry_count = 3000
    db.session.commit()
    tries = []

    def fail(*args, **kwargs):
        tries.append(1)
        raise ConnectionError('down')

    monkeypatch.setattr(gateway.safe_http, 'post', fail)
    service._forward(endpoint, SimpleNamespace(event_id='e'), b'{}', {})
    assert len(tries) == 20


def test_queue_groups_belong_to_their_owner(client, db, stranger, reader, admin):
    made = client.post('/api/v1/queue/groups', headers=headers_for(stranger),
                       json={'name': 'private', 'slug': 'private-a', 'config': {'k': 'canary'}})
    slug = made.get_json()['group']['slug']
    other = make_user(db, 'other-dev', role='developer')
    assert 'canary' not in client.get('/api/v1/queue/groups?owner_type=system',
                                      headers=headers_for(other)).get_data(as_text=True)
    for path in ('', '/queues', '/stats'):
        url = f'/api/v1/queue/groups/{slug}{path}'
        assert client.get(url, headers=headers_for(other)).status_code == 403, path
        assert client.get(url, headers=headers_for(stranger)).status_code == 200, path
        assert client.get(url, headers=headers_for(admin)).status_code == 200, path
    assert client.post('/api/v1/queue/groups', headers=headers_for(reader),
                       json={'name': 'vw'}).status_code == 403


# --- assistant ----------------------------------------------------------------

def test_the_assistant_uses_the_same_doors(app, db, monkeypatch, paired, stranger, admin):
    from app.services import ai_attachment_registry as registry
    from app.services import ai_tools_builtin as tools
    from app.services.docker_service import DockerService
    server, boss, _ = paired
    with pytest.raises(registry.AttachmentNotFoundError):
        registry._resolve_server(stranger, server.id)
    assert registry._resolve_server(boss, server.id)

    monkeypatch.setattr(DockerService, 'list_containers', classmethod(
        lambda cls, all_containers=True: [{'id': 'a' * 12, 'name': 'theirs'}]))
    for user, expected in ((stranger, 0), (admin, 1)):
        token = tools.tool_caller.set(user)
        try:
            assert len(tools.list_docker_containers()) == expected
        finally:
            tools.tool_caller.reset(token)


def test_attaching_a_service_needs_edit_access_to_it(client, db, monkeypatch, shop, reader):
    from app.services.app_attachment_service import AppAttachmentService
    mine = make_application(db, name='mine', user_id=reader.id)
    monkeypatch.setattr(AppAttachmentService, 'attach_connection',
                        classmethod(lambda *a, **k: pytest.fail('attached')))
    response = client.post(f'/api/v1/apps/{mine.id}/attachments/postgres', headers=headers_for(reader),
                           json={'service_app_id': shop.id})
    assert response.status_code == 403


def test_a_server_template_keeps_its_files_for_admins(client, db, admin, reader):
    from app.models.server_template import ServerTemplate
    template = ServerTemplate(name='base', category='web')
    template.files = [{'path': '/etc/app.conf', 'content': 'password=hunter2'}]
    template.users = [{'name': 'deploy', 'ssh_key': 'ssh-ed25519 AAAA'}]
    db.session.add(template)
    db.session.commit()
    for url in ('/api/v1/server-templates/', f'/api/v1/server-templates/{template.id}'):
        shown = client.get(url, headers=headers_for(reader)).get_data(as_text=True)
        assert 'base' in shown and 'hunter2' not in shown and 'ssh-ed25519' not in shown
        assert 'hunter2' in client.get(url, headers=headers_for(admin)).get_data(as_text=True)


def test_the_login_in_an_extension_address_is_not_shown(app):
    from app.models.plugin import InstalledPlugin
    plugin = InstalledPlugin(name='x', slug='x',
                             source_url='https://me:tok@files.test/x.zip?sig=abc')
    assert plugin.to_dict()['source_url'] == 'https://files.test/x.zip'


@pytest.mark.fresh_app
def test_a_status_page_monitor_keeps_its_target_for_admins(app, client, db, admin, reader):
    import importlib.util
    import sys
    from pathlib import Path
    from app.models.status_page import StatusComponent, StatusPage
    source = Path(app.root_path) / 'plugins' / 'serverkit-status'
    spec = importlib.util.spec_from_file_location(
        'sk_status_ext', source / '__init__.py', submodule_search_locations=[str(source)])
    sys.modules['sk_status_ext'] = importlib.util.module_from_spec(spec)
    app.register_blueprint(importlib.import_module('sk_status_ext.status_pages').status_pages_bp,
                           name='sk_status_ext', url_prefix='/status-ext')
    page = StatusPage(name='Public', slug='public')
    db.session.add(page)
    db.session.commit()
    db.session.add(StatusComponent(name='api', page_id=page.id, check_type='http',
                                   check_target='http://10.0.0.5/health?key=s3cret'))
    db.session.commit()
    url = f'/status-ext/{page.id}/components'
    assert 's3cret' not in client.get(url, headers=headers_for(reader)).get_data(as_text=True)
    assert 's3cret' in client.get(url, headers=headers_for(admin)).get_data(as_text=True)
