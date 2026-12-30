"""Creating an environment of a WordPress site, up to what its containers see.

Docker is played by ``Daemon``: it remembers which folder a started container
has mounted and does what the WordPress image does on first start, so a folder
that is swapped under the container shows up here as it does on a server.
"""
import os
import shutil

import pytest
import yaml

from app import db
from app.models import Domain
from app.models.wordpress_site import WordPressSite
from app.services import environment_pipeline_service as module
from app.services.db_sync_service import DatabaseSyncService
from app.services.docker_service import DockerService
from app.services.environment_docker_service import EnvironmentDockerService
from app.services.environment_domain_service import EnvironmentDomainService
from factories import make_application, make_user

Pipeline = module.EnvironmentPipelineService

STACK_ENV = ['WORDPRESS_DB_HOST=db', 'WORDPRESS_DB_NAME=wordpress',
             'WORDPRESS_DB_USER=wordpress', 'WORDPRESS_DB_PASSWORD=pa=ss']


def _mount(folder):
    """The folder's identity. Held open like a mount holds it: a deleted
    folder's inode number is otherwise free for the next one to reuse."""
    if os.name != 'nt':
        os.open(folder, os.O_RDONLY)
    return os.stat(folder).st_ino


class Daemon:
    def __init__(self):
        self.containers = []   # rows of `docker ps`
        self.volumes = {}      # container id -> its /var/www/html on this disk
        self.mounted = None    # identity of the folder the environment mounted
        self.folder = None

    def add(self, cid, folder, files, service='wordpress'):
        self.containers.append({'id': cid, 'name': cid, 'service': service,
                                'project': os.path.basename(str(folder)),
                                'working_dir': str(folder), 'state': 'running'})
        self.volumes[cid] = str(files)

    def list(self, all_containers=False):
        return list(self.containers)

    def inspect(self, cid):
        return {'Config': {'Env': STACK_ENV}} if cid in self.volumes else None

    def run(self, args, timeout=60, **kwargs):
        assert args[0] == 'cp', args
        cid, path = args[-2].split(':', 1)
        assert path == '/var/www/html/.'
        assert not {'-L', '--follow-link'} & set(args)
        shutil.copytree(self.volumes[cid], args[-1], symlinks=True, dirs_exist_ok=True)
        return {'success': True, 'output': '', 'error': None}

    def start(self, compose_path):
        self.folder = os.path.join(os.path.dirname(compose_path), 'wordpress')
        os.makedirs(self.folder, exist_ok=True)
        self.mounted = _mount(self.folder)
        for name, text in (('index.php', 'stock'), ('wp-config.php', 'own config')):
            path = os.path.join(self.folder, name)
            if not os.path.exists(path):
                with open(path, 'w') as f:
                    f.write(text)
        return {'success': True}

    def read(self, *parts):
        """A file as the running container sees it."""
        assert os.stat(self.folder).st_ino == self.mounted, 'the mounted folder was replaced'
        with open(os.path.join(self.folder, *parts)) as f:
            return f.read()


@pytest.fixture
def daemon(app, tmp_path, monkeypatch):
    daemon = Daemon()
    monkeypatch.setattr(EnvironmentDockerService, 'APPS_DIR', str(tmp_path / 'apps'))
    monkeypatch.setattr(EnvironmentDockerService, '_find_available_port', lambda: 8399)
    monkeypatch.setattr(EnvironmentDockerService, 'start_environment', daemon.start)
    monkeypatch.setattr(EnvironmentDockerService, 'destroy_environment',
                        lambda path, remove_volumes=False: shutil.rmtree(os.path.dirname(path)))
    monkeypatch.setattr(EnvironmentDomainService, 'create_nginx_config',
                        lambda **kwargs: {'success': True})
    monkeypatch.setattr(DockerService, 'list_compose_containers', daemon.list)
    monkeypatch.setattr(DockerService, 'get_container', daemon.inspect)
    monkeypatch.setattr(DockerService, 'run', daemon.run)
    monkeypatch.setattr(Pipeline, '_wait_for_mysql', lambda *a, **k: True)
    monkeypatch.setattr(module, 'run_privileged', lambda *a, **k: None)
    return daemon


@pytest.fixture
def clones(monkeypatch, tmp_path):
    """The arguments of every database clone, by the route it took."""
    calls = {'containers': [], 'host': []}

    def between(**kwargs):
        calls['containers'].append(kwargs)
        return {'success': True}

    def host(**kwargs):
        calls['host'].append(kwargs)
        dump = tmp_path / 'host.sql'
        dump.write_text('-- dump')
        return {'success': True, 'snapshot': {'file_path': str(dump)}}

    monkeypatch.setattr(DatabaseSyncService, 'clone_between_containers', between)
    monkeypatch.setattr(DatabaseSyncService, 'create_snapshot', host)
    monkeypatch.setattr(DatabaseSyncService, 'import_to_container', lambda **kwargs: {'success': True})
    return calls


def _files(folder, text):
    (folder / 'wp-content' / 'plugins').mkdir(parents=True)
    (folder / 'index.php').write_text(text)
    (folder / 'wp-content' / 'plugins' / 'shop.php').write_text(text)
    (folder / 'wp-config.php').write_text(f'{text} config')


def _site(root, domains=(), name='shop', **fields):
    application = make_application(db, name=name, app_type='wordpress', root_path=str(root),
                                   user_id=make_user(db).id)
    for host, primary in domains:
        db.session.add(Domain(name=host, is_primary=primary, application_id=application.id))
    site = WordPressSite(application_id=application.id, environment_type='production',
                         is_production=True, **fields)
    db.session.add(site)
    db.session.commit()
    return site


@pytest.fixture
def container_site(daemon, tmp_path):
    """A site as the WordPress template installs it: the folder holds the
    compose file, the WordPress files are in a volume."""
    def make(domains=()):
        root = tmp_path / 'shop'
        root.mkdir()
        (root / 'docker-compose.yml').write_text('services: {}')
        volume = tmp_path / 'volume'
        _files(volume, 'production')
        daemon.add('shop-db', root, volume, service='db')
        daemon.add('shop-wp', root, volume)
        return _site(root, domains, compose_project_name='shop')
    return make


def _create(site, env_type='staging', **config):
    return Pipeline.create_project_environment(site.id, env_type, config, site.application.user_id)


# --- the site's domain -----------------------------------------------------

@pytest.mark.parametrize('env_type,config,host', [
    ('staging', {}, 'staging.shop.example'),
    ('development', {}, 'dev.shop.example'),
    ('multidev', {'branch': 'new-cart'}, 'new-cart.shop.example'),
    ('staging', {'domain': 'try.test'}, 'try.test'),
])
def test_environment_of_a_site_with_a_domain(container_site, clones, tmp_path, env_type, config, host):
    result = _create(container_site([('shop.example', True)]), env_type, **config)
    assert result['success'], result.get('error')
    assert result['domain'] == host

    # The new host contains the old one, so replacing twice would double it.
    dump, changed = tmp_path / 'dump.sql', tmp_path / 'changed.sql'
    dump.write_text("('siteurl','https://shop.example'),('home','http://shop.example/a')\n")
    (clone,) = clones['containers']
    DatabaseSyncService._transform_dump(str(dump), str(changed), clone['options'])
    assert changed.read_text() == f"('siteurl','https://{host}'),('home','http://{host}/a')\n"


def test_the_domain_is_the_one_wordpress_uses(container_site, clones):
    site = container_site([('old.example', False), ('shop.apps.example', False), ('shop.example', True)])
    site.application.domains[0].soft_delete()
    db.session.commit()
    assert Pipeline._get_primary_domain(site) == 'shop.example'
    assert _create(site)['domain'] == 'staging.shop.example'


def test_sync_replaces_the_domain_once(container_site, clones, monkeypatch):
    site = container_site([('shop.example', True)])
    environment = _site('unused', [('staging.shop.example', True)], name='shop-staging')
    environment.is_production, environment.environment_type = False, 'staging'
    environment.production_site_id = site.id
    db.session.commit()
    replaced = []
    monkeypatch.setattr(DatabaseSyncService, 'clone_database',
                        lambda **kwargs: replaced.append(kwargs['options']['search_replace'])
                        or {'success': True})
    monkeypatch.setattr(Pipeline, '_send_notification', lambda *a, **k: None)
    result = Pipeline.sync_from_production(environment.id, 'database')
    assert result['success'], result.get('error')
    assert replaced == [{'shop.example': 'staging.shop.example'}]


def test_a_hostname_of_another_service_is_refused(container_site, clones, daemon):
    other = make_application(db, name='other')
    db.session.add(Domain(name='staging.shop.example', application_id=other.id))
    db.session.commit()
    result = _create(container_site([('shop.example', True)]))
    assert not result['success'] and 'staging.shop.example' in result['error']
    assert daemon.mounted is None


# --- the container limits --------------------------------------------------

def _compose_of(tmp_path):
    files = list((tmp_path / 'apps').rglob('docker-compose.yml'))
    return yaml.safe_load(files[0].read_text()) if files else None


@pytest.mark.parametrize('name', ['memory_limit', 'cpu_limit', 'db_memory_limit', 'db_cpu_limit'])
def test_a_limit_cannot_carry_other_container_settings(container_site, clones, daemon, tmp_path, name):
    value = "1'\n    privileged: true\n    x: '1" if 'cpu' in name else '512m\n    privileged: true'
    result = _create(container_site(), resource_limits={name: value})
    assert not result['success'] and 'limit must be' in result['error']
    assert daemon.mounted is None and _compose_of(tmp_path) is None


def test_limits_apply_and_replace_nothing_else(container_site, clones, tmp_path):
    result = _create(container_site(), resource_limits={
        'memory_limit': '512M', 'cpu_limit': 1.5, 'db_memory_limit': '',
        'wp_port': '80:80"\n    privileged: true\n    x: "', 'db_name': 'other'})
    assert result['success'], result.get('error')
    services = _compose_of(tmp_path)['services']
    limits = {name: s['deploy']['resources']['limits'] for name, s in services.items()}
    assert limits == {'wordpress': {'memory': '512m', 'cpus': '1.5'},
                      'db': {'memory': '384M', 'cpus': '0.25'}}
    assert services['wordpress']['ports'] == ['127.0.0.1:8399:80']
    assert not any('privileged' in s for s in services.values())
    assert clones['containers'][0]['target_db'] == 'wp_shop_staging'


# --- the WordPress files ---------------------------------------------------

def test_container_site_files_come_from_its_own_container(container_site, clones, daemon, tmp_path):
    site = container_site()
    # An owner can put any name in their compose file. Only the folder a
    # container was started from says whose it is.
    foreign = tmp_path / 'foreign'
    _files(foreign, 'other tenant')
    daemon.containers.insert(0, {**daemon.containers[-1], 'id': 'foreign',
                                 'working_dir': str(tmp_path / 'elsewhere')})
    daemon.volumes['foreign'] = str(foreign)

    result = _create(site)
    assert result['success'], result.get('error')
    assert daemon.read('index.php') == 'production'
    assert daemon.read('wp-content', 'plugins', 'shop.php') == 'production'
    assert not os.path.exists(os.path.join(daemon.folder, 'docker-compose.yml'))
    # Production's own settings would point the copy at production's database.
    assert daemon.read('wp-config.php') == 'own config'


def test_host_site_files_still_come_from_its_folder(daemon, clones, tmp_path):
    root = tmp_path / 'shop'
    _files(root, 'production')
    result = _create(_site(root, db_name='shop', db_prefix='shop_'))
    assert result['success'], result.get('error')
    assert daemon.read('index.php') == 'production'
    assert daemon.read('wp-config.php') == 'own config'
    assert (root / 'wp-config.php').read_text() == 'production config'
    assert len(clones['host']) == 1 and not clones['containers']
    with open(os.path.join(os.path.dirname(daemon.folder), '.env')) as f:
        assert 'TABLE_PREFIX=shop_\n' in f.readlines()


def test_no_environment_without_the_files(container_site, clones, daemon):
    site = container_site()
    daemon.containers.clear()
    result = _create(site)
    assert not result['success'] and 'container' in result['error']
    assert daemon.mounted is None
    assert WordPressSite.query.count() == 1
    assert not os.path.exists(EnvironmentDockerService.get_env_directory('shop', 'staging'))


def test_copy_keeps_a_folder_that_is_already_mounted(tmp_path, monkeypatch):
    monkeypatch.setattr(module, 'run_privileged', lambda *a, **k: None)
    source, target = tmp_path / 'source', tmp_path / 'target'
    _files(source, 'production')
    _files(target, 'old')
    (target / 'wp-content' / 'gone.php').write_text('old')
    mounted = _mount(target)
    assert Pipeline._copy_wordpress_files(str(source), str(target))['success']
    assert os.stat(target).st_ino == mounted
    assert (target / 'index.php').read_text() == 'production'
    assert not (target / 'wp-content' / 'gone.php').exists()


@pytest.mark.skipif(os.name == 'nt', reason='symlinks need admin rights on Windows')
def test_copy_does_not_follow_links(tmp_path, monkeypatch):
    monkeypatch.setattr(module, 'run_privileged', lambda *a, **k: None)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'secret').write_text('host file')
    source, target = tmp_path / 'source', tmp_path / 'target'
    _files(source, 'production')
    (source / 'link').symlink_to(outside)
    target.mkdir()
    (target / 'stale').symlink_to(outside)
    assert Pipeline._copy_wordpress_files(str(source), str(target))['success']
    assert (target / 'link').is_symlink()
    assert not os.path.lexists(target / 'stale')

    shutil.rmtree(target)
    target.symlink_to(outside)
    assert not Pipeline._copy_wordpress_files(str(source), str(target))['success']
    assert (outside / 'secret').read_text() == 'host file'


# --- the database ----------------------------------------------------------

def test_container_site_database_comes_from_its_own_stack(container_site, clones, tmp_path):
    result = _create(container_site())
    assert result['success'], result.get('error')
    (clone,) = clones['containers']
    assert not clones['host']
    assert clone['source_compose_path'] == str(tmp_path / 'shop' / 'docker-compose.yml')
    assert [clone[f'source_{key}'] for key in ('db', 'user', 'password')] == [
        'wordpress', 'wordpress', 'pa=ss']


@pytest.mark.parametrize('broken,answer,error', [
    ((Pipeline, '_wait_for_mysql'), False, 'did not start in time'),
    ((DatabaseSyncService, 'clone_between_containers'),
     {'success': False, 'error': 'import failed'}, 'import failed'),
])
def test_no_environment_without_the_database(container_site, clones, monkeypatch, broken, answer, error):
    """An empty copy would show the WordPress installer to whoever opens it."""
    monkeypatch.setattr(*broken, lambda *a, **k: answer)
    site = container_site()
    result = _create(site)
    assert not result['success'] and error in result['error']
    assert WordPressSite.query.count() == 1
    assert not os.path.exists(EnvironmentDockerService.get_env_directory('shop', 'staging'))


@pytest.mark.parametrize('ready_after,ready', [(100, True), (10 ** 6, False)])
def test_a_slow_first_start_of_mysql_is_waited_for(monkeypatch, ready_after, ready):
    clock = [0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(module.time, 'sleep', lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(EnvironmentDockerService, 'exec_in_container',
                        lambda *a: {'success': clock[0] >= ready_after})
    assert Pipeline._wait_for_mysql('compose.yml', 'wp', 'x') is ready


def test_mysql_is_ready_only_when_it_answers_over_the_network(monkeypatch):
    """The image first runs a socket-only server to set itself up, then stops
    it. An import that starts against that one is cut off."""
    commands = []

    def run(compose_path, service, command):
        commands.append(command)
        return {'success': True}

    monkeypatch.setattr(EnvironmentDockerService, 'exec_in_container', run)
    assert Pipeline._wait_for_mysql('compose.yml', 'wp', 'x')
    assert '-h 127.0.0.1' in commands[0]
