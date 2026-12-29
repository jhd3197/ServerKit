"""A service that non-admins can change gets nothing on the server by itself.

The compose file of such a service used to run as written, so mounting ``/`` or
the Docker socket was root on the host. See compose_access_service.
"""
import json
import os
import shutil
import subprocess

import pytest
import yaml

from app import db
from app.models import Application
from app.models.workspace import ResourceGrant
from app.services import compose_access_service as access
from app.services.compose_access_service import ComposeAccessError, ComposeAccessService
from app.services.docker_service import DockerService

from factories import headers_for, make_application, make_user


def ask(service=None, root='/srv/apps/shop', files=(), foreign=None, **top):
    config = {'name': 'shop', 'services': {'web': {'image': 'nginx', **(service or {})}}, **top}
    return list(access.findings(config, root, files=files, foreign=foreign))


def bind(source, target='/x', **extra):
    return {'type': 'bind', 'source': source, 'target': target, **extra}


# --- what counts as asking ------------------------------------------------

@pytest.mark.parametrize('service,words', [
    ({'privileged': True}, 'privileged mode'),
    ({'cap_add': ['SYS_ADMIN']}, 'SYS_ADMIN'),
    ({'devices': [{'source': '/dev/sda', 'target': '/dev/sda'}]}, '/dev/sda'),
    ({'security_opt': ['apparmor:unconfined']}, 'apparmor:unconfined'),
    ({'network_mode': 'host'}, 'network_mode host'),
    ({'network_mode': 'container:other'}, 'container:other'),
    ({'pid': 'host'}, 'pid host'),
    ({'ipc': 'host'}, 'ipc host'),
    ({'userns_mode': 'host'}, 'userns_mode host'),
    ({'logging': {'driver': 'syslog'}}, 'log driver syslog'),
    ({'volumes_from': ['container:other']}, 'volumes_from'),
    ({'provider': {'type': './run-me'}}, 'provider'),
    ({'post_start': [{'command': 'id', 'privileged': True}]}, 'post_start'),
    ({'use_api_socket': True}, 'use_api_socket'),
    ({'annotations': {'org.systemd.property.X': '1'}}, 'annotations'),
    ({'something_new': 1}, 'something_new'),
    ({'env_file': [{'path': '/opt/serverkit/.env'}]}, 'serverkit'),
    ({'build': {'context': '/'}}, 'a build from the server path'),
    ({'build': {'context': '.', 'dockerfile': '../other/Dockerfile'}}, 'a Dockerfile at'),
    ({'build': {'context': '.', 'additional_contexts': {'h': '/etc'}}}, 'a build from the server path'),
    ({'build': {'context': '.', 'network': 'host'}}, 'build setting network'),
    ({'build': {'context': '.', 'privileged': True}}, 'build setting privileged'),
    ({'build': {'context': '.', 'ssh': ['default']}}, 'build setting ssh'),
    ({'build': {'context': '.', 'cache_to': ['type=local,dest=/etc']}}, 'build setting cache_to'),
    ({'volumes': [bind('/')]}, 'the server path'),
    ({'volumes': [bind('/var/run/docker.sock')]}, 'docker.sock'),
    ({'volumes': [bind('/etc/passwd', read_only=True)]}, 'passwd'),
    ({'volumes': [bind('/srv/apps/shop')]}, 'its whole project folder'),
    ({'volumes': [bind('/srv/apps/shop/.git')]}, '.git'),
    ({'volumes': [bind('/srv/apps/shop/docker-compose.yml')]}, 'docker-compose.yml'),
    ({'volumes': [bind('/srv/apps/shop/data'), bind('/srv/apps/shop/data/in', '/y')]},
     'another mount can replace'),
    ({'volumes': [bind('/srv/apps/shop/data', bind={'propagation': 'rshared'})]}, 'propagation'),
    ({'volumes': [{'type': 'npipe', 'source': 'x', 'target': 'y'}]}, 'npipe'),
])
def test_requests_for_the_server_are_found(service, words):
    found = ask(service)
    assert found and any(words in item for item in found), found


@pytest.mark.parametrize('service', [
    {},
    {'privileged': False, 'cap_add': [], 'network_mode': 'bridge', 'pid': None},
    {'network_mode': 'service:db', 'ipc': 'private', 'security_opt': ['no-new-privileges:true']},
    {'volumes': [bind('/srv/apps/shop/data'), bind('/srv/apps/shop/conf', '/c', read_only=True)]},
    {'volumes': [bind('/srv/apps/shop', read_only=True)]},
    {'volumes': [bind('/etc/localtime', read_only=True)]},
    {'volumes': [{'type': 'volume', 'source': 'data', 'target': '/d'}, {'type': 'tmpfs', 'target': '/t'}]},
    {'build': {'context': '/srv/apps/shop/web', 'dockerfile': 'Dockerfile', 'args': {'A': '1'}}},
    {'build': {'context': 'https://github.com/o/r.git'}},
    {'env_file': [{'path': '/srv/apps/shop/.env'}], 'ports': [{'target': 80, 'published': '8080'}]},
    {'deploy': {'resources': {'limits': {'memory': '64M'}}}, 'logging': {'driver': 'json-file'}},
])
def test_ordinary_projects_ask_for_nothing(service):
    assert ask(service, volumes={'data': {'name': 'shop_data'}},
               networks={'default': {'name': 'shop_default'}}) == []


def test_a_link_in_the_project_is_followed(tmp_path):
    root = tmp_path / 'shop'
    root.mkdir()
    try:
        (root / 'data').symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip('links need extra rights here')
    assert any('through' in item for item in ask({'volumes': [bind(str(root / 'data'))]}, str(root)))


def test_other_projects_are_out_of_reach():
    volume = {'volumes': [{'type': 'volume', 'source': 'db', 'target': '/d'}]}
    assert ask(volume, volumes={'db': {'name': 'victim_db'}},
               foreign={('volume', 'victim_db'): 'the volume victim_db'})
    assert ask(volume, volumes={'db': {'driver_opts': {'type': 'none', 'o': 'bind', 'device': '/'}}})
    assert ask({'networks': {'v': None}}, networks={'v': {'name': 'victim_default'}},
               foreign={('network', 'victim_default'): 'the network victim_default'})
    assert ask({'networks': {'v': None}}, networks={'v': {'driver': 'macvlan'}})
    assert ask(secrets={'s': {'file': '/root/.ssh/id_ed25519'}})
    assert ask(name='victim', foreign={('project', 'victim'): 'the project name victim'})


@pytest.mark.parametrize('text,words', [
    ('include: [/opt/victim/docker-compose.yml]\nservices: {}', 'included files'),
    ('services: {web: {extends: {file: /opt/victim/docker-compose.yml, service: db}}}', 'settings from'),
    ('services: {web: {env_file: /opt/serverkit/.env}}', 'env file'),
    ('services: {web: {env_file: ["${WHERE}"]}}', 'env file'),
    ('services: {web: {env_file: !override [../other/.env]}}', 'env file'),
])
def test_files_that_disappear_when_resolved_are_found(tmp_path, text, words):
    path = tmp_path / 'docker-compose.yml'
    path.write_text(text)
    assert any(words in item for item in ask(root=str(tmp_path), files=[str(path)]))


def test_allowed_access_is_tied_to_what_runs():
    def digest(**service):
        config = {'name': 'shop', 'services': {'web': {'image': 'traefik:3', 'privileged': True, **service}}}
        return access.findings(config, '/srv/apps/shop')
    assert digest() == digest(environment={'A': '1'})
    assert digest() != digest(command=['sh', '-c', 'id'])
    assert digest() != digest(image='evil')


# --- who it applies to, and allowing --------------------------------------

SOCKET = {'volumes': [bind('/var/run/docker.sock')]}


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A compose project on disk whose resolved form the test controls."""
    root = tmp_path / 'shop'
    root.mkdir()
    (root / 'docker-compose.yml').write_text('services: {web: {image: nginx}}')
    monkeypatch.setattr('app.paths.SERVERKIT_CONFIG_DIR', str(tmp_path / 'config'))
    state = {'root': str(root), 'service': {}, 'ran': []}

    def run_compose(cmd, *, cwd=None, timeout=None):
        if 'config' in cmd:
            config = {'name': 'shop', 'services': {'web': {'image': 'nginx', **state['service']}}}
            return {'success': True, 'output': yaml.safe_dump(config), 'error': None}
        state['ran'].append(cmd)
        return {'success': True, 'output': '', 'error': None}
    monkeypatch.setattr(DockerService, 'run_compose', staticmethod(run_compose))
    monkeypatch.setattr(DockerService, '_get_compose_cmd', staticmethod(lambda: ['docker', 'compose']))
    monkeypatch.setattr(DockerService, 'run', staticmethod(lambda *a, **k: {'success': False}))
    return state


def _app(project, **overrides):
    return make_application(db, name='shop', root_path=project['root'], **overrides)


def test_a_developers_service_is_refused_until_an_admin_allows_it(client, auth_headers, project):
    owner = make_user(db, role='developer')
    app = _app(project, user_id=owner.id)
    project['service'] = SOCKET
    result = DockerService.compose_up(project['root'])
    assert not result['success'] and 'docker.sock' in result['error']
    assert project['ran'] == []

    url = f'/api/v1/apps/{app.id}/host-access'
    waiting = client.get(url, headers=headers_for(owner)).get_json()['requested']
    assert len(waiting) == 1
    assert client.get(f'/api/v1/apps/{app.id}', headers=headers_for(owner)
                      ).get_json()['app']['host_access_requested'] == waiting

    body = {'items': waiting}
    assert client.post(f'{url}/allow', json=body, headers=headers_for(owner)).status_code == 403
    assert client.post(f'{url}/allow', json={'items': []}, headers=auth_headers).status_code == 409
    assert client.post(f'{url}/allow', json={'items': ['web: something else']},
                       headers=auth_headers).status_code == 409
    assert client.post(f'{url}/allow', json=body, headers=auth_headers).status_code == 200

    assert DockerService.compose_up(project['root'])['success']
    project['service'] = {**SOCKET, 'command': ['sh', '-c', 'evil']}
    assert not DockerService.compose_up(project['root'])['success']


def test_what_was_checked_is_what_runs(app, project):
    row = _app(project, user_id=make_user(db, role='developer').id)
    assert DockerService.compose_up(project['root'])['success']
    cmd = project['ran'][0]
    copy = cmd[cmd.index('-f') + 1]
    assert cmd[cmd.index('-p') + 1] == 'shop'
    assert cmd[cmd.index('--project-directory') + 1] == project['root']
    assert not copy.startswith(project['root'])
    assert copy.endswith(f'app-{row.id}.yml')
    assert yaml.safe_load(open(copy))['services']['web']['image'] == 'nginx'
    if os.name == 'posix':
        assert os.stat(copy).st_mode & 0o777 == 0o600


@pytest.mark.parametrize('start', [
    lambda root: DockerService.compose_up(root),
    lambda root: DockerService.compose_up_streaming(root, lambda line: None),
    lambda root: DockerService.compose_build(root),
    lambda root: DockerService.compose_restart(root),
])
def test_every_way_to_start_a_project_is_checked(app, project, monkeypatch, start):
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('started'))
    monkeypatch.setattr(DockerService, '_is_compose_v2', staticmethod(lambda: True), raising=False)
    _app(project, user_id=make_user(db, role='developer').id)
    project['service'] = SOCKET
    assert not start(project['root'])['success']
    assert project['ran'] == []


def test_a_one_off_command_is_checked(app, project):
    from app.services.bootstrap_service import BootstrapService
    row = _app(project, user_id=make_user(db, role='developer').id)
    project['service'] = SOCKET
    result = BootstrapService._docker_run(row, 'web', 'true', 5)
    assert not result['success'] and 'docker.sock' in result['error']


def test_slots_are_rendered_from_what_was_checked(app, project):
    from app.services import slot_compose_service
    row = _app(project, user_id=make_user(db, role='developer').id)
    project['service'] = SOCKET
    config, error = slot_compose_service.merged_config(row)
    assert config is None and 'docker.sock' in error


def test_an_admins_own_service_runs_as_before(app, project):
    row = _app(project)
    project['service'] = SOCKET
    assert DockerService.compose_up(project['root'])['success']
    assert '--project-directory' not in project['ran'][0]

    # What it used while only admins could change it stays allowed afterwards.
    db.session.add(ResourceGrant(user_id=make_user(db, role='developer').id, role='editor',
                                 resource_type='application', resource_id=row.id))
    db.session.commit()
    assert ComposeAccessService.others_can_change(row)
    assert DockerService.compose_up(project['root'])['success']
    project['service'] = {'privileged': True}
    assert not DockerService.compose_up(project['root'])['success']


def test_a_read_grant_does_not_count_as_changing(app, project):
    row = _app(project)
    db.session.add(ResourceGrant(user_id=make_user(db, role='developer').id, role='viewer',
                                 resource_type='application', resource_id=row.id))
    db.session.commit()
    assert not ComposeAccessService.others_can_change(row)


def test_installed_services_keep_what_they_use(app, project, monkeypatch):
    owner = make_user(db, role='developer').id
    old = _app(project, user_id=owner, host_access=None)
    Application.query.filter_by(id=old.id).update({'host_access': None})
    db.session.commit()
    project['service'] = SOCKET
    assert ComposeAccessService.allow_what_is_installed() == 1, 'Docker is not answering'
    monkeypatch.setattr(DockerService, 'run',
                        staticmethod(lambda args, **k: {'success': args == ['version']}))
    assert ComposeAccessService.allow_what_is_installed() == 0
    assert DockerService.compose_up(project['root'])['success']
    project['service'] = {'privileged': True}
    assert not DockerService.compose_up(project['root'])['success']


def test_a_start_before_the_first_run_is_not_refused(app, project):
    row = _app(project, user_id=make_user(db, role='developer').id)
    Application.query.filter_by(id=row.id).update({'host_access': None})
    db.session.commit()
    project['service'] = SOCKET
    assert DockerService.compose_up(project['root'])['success']
    project['service'] = {'privileged': True}
    assert not DockerService.compose_up(project['root'])['success']


@pytest.mark.parametrize('role,starts', [('admin', True), ('developer', False)])
def test_a_template_an_admin_installs_may_use_what_it_asks_for(app, project, role, starts):
    row = _app(project, user_id=make_user(db, role='developer').id)
    project['service'] = SOCKET
    ComposeAccessService.remember_install(row, make_user(db, role=role).id)
    assert DockerService.compose_up(project['root'])['success'] is starts


def test_a_shared_folder_goes_by_the_service_others_can_change(app, project):
    _app(project)
    make_application(db, name='second', root_path=project['root'],
                     user_id=make_user(db, role='developer').id)
    project['service'] = SOCKET
    assert not DockerService.compose_up(project['root'])['success']


def test_a_project_name_in_use_elsewhere_is_refused(app, project, tmp_path, monkeypatch):
    _app(project, user_id=make_user(db, role='developer').id)
    assert DockerService.compose_up(project['root'])['success']
    folders = [project['root'], str(tmp_path / 'moved-away')]
    monkeypatch.setattr(DockerService, 'run', staticmethod(
        lambda args, **k: {'success': args[0] == 'ps', 'output': '\n'.join(folders)}))
    assert DockerService.compose_up(project['root'])['success']
    (tmp_path / 'victim').mkdir()
    folders.append(str(tmp_path / 'victim'))
    result = DockerService.compose_up(project['root'])
    assert not result['success'] and 'another service uses' in result['error']


def test_projects_without_a_service_are_left_alone(app, project):
    assert ComposeAccessService.checked(['docker', 'compose'], project['root']) == ['docker', 'compose']


def test_a_project_without_a_compose_file_is_refused(app, project):
    os.remove(os.path.join(project['root'], 'docker-compose.yml'))
    _app(project, user_id=make_user(db, role='developer').id, compose_file=None)
    with pytest.raises(ComposeAccessError):
        ComposeAccessService.checked(['docker', 'compose'], project['root'])


# --- against the real thing -----------------------------------------------

@pytest.mark.skipif(shutil.which('docker') is None, reason='needs the docker compose CLI')
def test_against_real_compose(app, tmp_path, monkeypatch):
    """Resolving needs only the CLI, not a running daemon."""
    if subprocess.run(['docker', 'compose', 'version'], capture_output=True, timeout=30).returncode:
        pytest.skip('needs the docker compose CLI')
    root = tmp_path / 'shop'
    root.mkdir()
    monkeypatch.setattr('app.paths.SERVERKIT_CONFIG_DIR', str(tmp_path / 'config'))
    monkeypatch.setattr(DockerService, 'run', staticmethod(lambda *a, **k: {'success': False}))
    make_application(db, name='shop', root_path=str(root), user_id=make_user(db, role='developer').id)
    make_application(db, name='victim', root_path=str(tmp_path / 'victim'))

    def write(service, env='', **top):
        (root / 'docker-compose.yml').write_text(yaml.safe_dump(
            {'services': {'web': {'image': 'nginx', **service}}, **top}))
        (root / '.env').write_text(env)
        return ComposeAccessService.checked(['docker', 'compose'], str(root))

    ordinary = {'ports': ['8080:80'], 'environment': {'PRICE': '$$5'}, 'env_file': ['.env'],
                'volumes': ['./data:/data', 'files:/files'], 'healthcheck': {'test': ['CMD', 'true']},
                'logging': {'driver': 'json-file', 'options': {'max-size': '10m'}}}
    cmd = write(ordinary, volumes={'files': {}})

    def hashes(command):
        return subprocess.run([*command, 'config', '--hash', '*'], cwd=root, capture_output=True,
                              text=True, timeout=30, check=True).stdout
    if '--no-env-resolution' in subprocess.run(['docker', 'compose', 'config', '--help'], timeout=30,
                                               capture_output=True, text=True).stdout:
        assert hashes(cmd) == hashes(['docker', 'compose']), 'containers would be recreated'

    for service, env in [({'privileged': True}, ''), ({'volumes': ['${WHERE}:/x']}, 'WHERE=/etc'),
                         ({'volumes': ['/:/host']}, ''), ({'build': '../'}, ''),
                         ({}, 'COMPOSE_PROJECT_NAME=victim')]:
        with pytest.raises(ComposeAccessError, match='asks for access'):
            write(service, env)
    assert json.loads(Application.query.filter_by(name='shop').one().host_access)['requested']
