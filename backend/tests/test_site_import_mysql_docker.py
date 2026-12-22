"""Exercise real MySQL restore and site selection with an isolated, cached mysql:8.4."""
import os
from pathlib import Path
import subprocess
import tarfile
import time

import pytest

from app.models import Application
from app.services import database_service
from app.services.site_import_service import SiteImportService
from app.utils import system
from test_plesk_import import _subscription
from test_site_import import _admin_user, _two_sites, apps_dir, imports_base  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.environ.get('SERVERKIT_DOCKER_DATABASE_BACKUPS') != '1',
    reason='Opt in to disposable database containers with SERVERKIT_DOCKER_DATABASE_BACKUPS=1',
)


@pytest.fixture
def mysql(monkeypatch):
    password = 'dummy-site-import-test'
    env = {**os.environ, 'MYSQL_ROOT_PASSWORD': password, 'MYSQL_PWD': password}
    container = subprocess.run(
        ['docker', 'run', '--rm', '-d', '--network', 'none', '--pull=never',
         '-e', 'MYSQL_ROOT_PASSWORD', 'mysql:8.4'],
        env=env, capture_output=True, text=True, timeout=45, check=True,
    ).stdout.strip()

    def in_container(command, *, env=None, timeout=None, **kwargs):
        assert command[0] == 'mysql'
        return system.run_checked(
            ['docker', 'exec', '-i', '-e', 'MYSQL_PWD', container, 'mysql',
             '-h', '127.0.0.1', *command[1:]],
            env={**os.environ, 'MYSQL_PWD': password}, timeout=45, **kwargs,
        )

    def query(sql):
        response = in_container(['mysql', '-N', '-B', '-u', 'root', '-e', sql])
        assert response['success'], response['error']
        return response['output'].strip()

    try:
        deadline = time.monotonic() + 90
        while True:
            ready = in_container(['mysql', '-u', 'root', '-e', 'SELECT 1'])
            if ready['success']:
                break
            if time.monotonic() >= deadline:
                pytest.fail(f"MySQL startup failed: {ready['error']}")
            time.sleep(1)
        monkeypatch.setattr(database_service, 'run_checked', in_container)
        yield query
    finally:
        subprocess.run(['docker', 'stop', '--timeout', '5', container],
                       timeout=45, capture_output=True, check=True)


@pytest.mark.parametrize('source,domain,name,table,marker,filename', [
    ('cpanel', 'example.com', 'alice_wp', 'wp_posts', '41', 'index.php'),
    ('cpanel', 'shop.example.com', 'alice_wp_shop', 'orders', '82', 'shop.txt'),
    ('plesk', 'shop.example.org', 'wp_store', 'posts', '73', 'index.php'),
])
@pytest.mark.usefixtures('imports_base', 'apps_dir')
def test_site_selection_and_restored_row(
        app, tmp_path, mysql,
        source, domain, name, table, marker, filename):
    _admin_user(app)
    if source == 'cpanel':
        imp = _two_sites(app, tmp_path)
    else:
        subscription = _subscription(tmp_path / 'site', '.tzst')
        archive = Path(SiteImportService.uploads_dir()) / 'subscription.tar'
        with tarfile.open(archive, 'w') as tar:
            tar.add(subscription, arcname='wrapper')
        imp = SiteImportService.create('auto', {'upload_path': 'uploads/' + archive.name})
        SiteImportService.analyze(imp)
    assert imp.source_type == source
    imp.set_options({'domain': domain, 'databases': [name]})
    SiteImportService.run(imp)
    assert imp.status == 'completed', imp.error
    site = Application.query.one()
    assert (Path(site.root_path) / filename).is_file()
    assert mysql(f'SELECT id FROM {name}.{table}') == marker
    assert mysql("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
                 "WHERE SCHEMA_NAME IN ('alice_wp', 'alice_wp_shop', 'wp_store')") == name
    if source == 'cpanel':
        expected = 'shopper' if domain == 'shop.example.com' else 'alice_wp'
        assert not (Path(site.root_path) / 'shop').exists()
        assert imp.get_result()['db_users'] == [{'user': expected, 'preserved_hash': False}]
        users = "WHERE User IN ('shopper', 'alice_wp')"
        assert mysql(f"SELECT User FROM mysql.user {users}") == expected
        assert mysql(f"SELECT Db FROM mysql.db {users}") == name
