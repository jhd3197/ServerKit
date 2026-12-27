"""A database that runs in a Docker container is dumped and restored inside
that container with `docker exec`.

Backups used to run `pg_dump` / `mysqldump` on the host against host:port, so
a container database needed a published port and a host client matching the
server version, even though ServerKit already tracks it as
`host_kind='docker'` with its `container_ref`.
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest


class Spy:
    def __init__(self):
        self.calls = []

    def __call__(self, cmd, *args, **kwargs):
        self.calls.append((cmd, kwargs))
        return {'success': True, 'output': '', 'error': '', 'returncode': 0}


def _patched(mod, spy_name, spy, client='mysql'):
    from app.services.database_service import DatabaseService
    return (patch.object(mod, 'is_command_available', lambda c: c == 'docker'),
            patch.object(mod, spy_name, spy),
            patch.object(DatabaseService, '_docker_db_client', staticmethod(lambda c: client)))


@pytest.mark.parametrize('db_type, client, tool, secret', [
    ('postgresql', 'mysql', 'pg_dump', 'PGPASSWORD'),
    ('mysql', 'mysql', 'mysqldump', 'MYSQL_PWD'),
    ('mysql', 'mariadb', 'mariadb-dump', 'MYSQL_PWD'),
])
def test_backup_dumps_inside_the_container(tmp_path, db_type, client, tool, secret):
    from app.services import backup_service as mod
    from app.services.backup_service import BackupService
    spy = Spy()
    a, b, c = _patched(mod, 'run_to_gzip', spy, client)
    with a, b, c:
        result = BackupService._backup_database_internal(
            db_type, 'shop', str(tmp_path),
            {'user': 'app', 'password': 's3cret', 'host': 'localhost', 'port': 5433,
             'container': 'shop-db-1'})

    assert result['success']
    cmd, kwargs = spy.calls[0]
    assert cmd[:5] == ['docker', 'exec', '-e', secret, 'shop-db-1']
    assert cmd[5] == tool
    assert cmd[-1] == 'shop'
    # Inside the container the client uses its own socket: no host or port.
    assert '-h' not in cmd and '-p' not in cmd and '-P' not in cmd
    assert 's3cret' not in cmd
    assert kwargs['env'][secret] == 's3cret'


@pytest.mark.parametrize('db_type, client, tool, secret', [
    ('postgresql', 'mysql', 'psql', 'PGPASSWORD'),
    ('mysql', 'mysql', 'mysql', 'MYSQL_PWD'),
    ('mysql', 'mariadb', 'mariadb', 'MYSQL_PWD'),
])
def test_restore_feeds_the_container_on_stdin(tmp_path, db_type, client, tool, secret):
    from app.services import backup_service as mod
    from app.services.backup_service import BackupService
    dump = tmp_path / 'shop.sql.gz'
    dump.write_bytes(b'')
    spy = Spy()
    a, b, c = _patched(mod, 'run_from_gzip', spy, client)
    with a, b, c, patch.object(BackupService, '_resolve_for_restore', lambda p: (p, None)):
        result = BackupService.restore_database(str(dump), db_type, 'shop', user='app',
                                                password='s3cret', port=5433,
                                                container='shop-db-1')

    assert result['success']
    cmd, kwargs = spy.calls[0]
    # -i: without it docker exec never forwards the dump on stdin.
    assert cmd[:6] == ['docker', 'exec', '-i', '-e', secret, 'shop-db-1']
    assert cmd[6] == tool
    assert '-h' not in cmd and '-p' not in cmd and '-P' not in cmd
    assert kwargs['env'][secret] == 's3cret'


def test_no_container_keeps_the_host_dump(tmp_path):
    from app.services import backup_service as mod
    from app.services.backup_service import BackupService
    spy = Spy()
    with patch.object(mod, 'is_command_available', lambda c: True), patch.object(mod, 'run_to_gzip', spy):
        BackupService._backup_database_internal(
            'postgresql', 'shop', str(tmp_path), {'user': 'u', 'host': '127.0.0.1', 'port': 5433})
    cmd = spy.calls[0][0]
    assert cmd[0] == 'pg_dump' and cmd[cmd.index('-p') + 1] == '5433'


def test_a_container_dump_needs_docker_not_pg_dump(tmp_path):
    from app.services import backup_service as mod
    from app.services.backup_service import BackupService
    with patch.object(mod, 'is_command_available', lambda c: False):
        result = BackupService._backup_database_internal(
            'postgresql', 'shop', str(tmp_path), {'container': 'shop-db-1'})
    assert result == {'success': False, 'error': 'docker not installed'}


@pytest.mark.parametrize('name', ['--privileged', '-e', 'a b', ''])
def test_a_container_name_cannot_become_a_docker_flag(name):
    from app.services.backup_service import BackupService
    if not name:
        assert BackupService._db_tool_cmd('pg_dump', name) == ['pg_dump']
        return
    with pytest.raises(ValueError):
        BackupService._db_tool_cmd('pg_dump', name)


def test_descriptor_carries_the_container_only_for_docker_rows():
    from app.services.managed_database_service import ManagedDatabaseService
    row = dict(engine='postgresql', name='shop', admin_username='app', admin_secret='pw',
               host='localhost', port=None, container_ref='shop-db-1')
    docker = ManagedDatabaseService.backup_descriptor(SimpleNamespace(host_kind='docker', **row))
    host = ManagedDatabaseService.backup_descriptor(SimpleNamespace(host_kind='host', **row))
    assert docker['container'] == 'shop-db-1'
    assert host['container'] is None


def test_scheduled_backup_and_restore_pass_the_container(tmp_path):
    from app.services.backup_policy_service import BackupPolicyService
    from app.services.backup_service import BackupService
    cfg = {'db_type': 'postgresql', 'db_name': 'shop', 'user': 'app', 'password': 'pw',
           'host': 'localhost', 'port': None, 'container': 'shop-db-1'}
    seen = {}

    def fake_backup(**kwargs):
        seen['backup'] = kwargs
        return {'success': False, 'error': 'stop here'}

    def fake_restore(**kwargs):
        seen['restore'] = kwargs
        return {'success': True}

    archive = tmp_path / 'shop.sql.gz'
    archive.write_bytes(b'')
    run = SimpleNamespace(get_metadata=lambda: {'primary_archive': str(archive)}, storage_path=None)
    with patch.object(BackupService, 'backup_database', staticmethod(fake_backup)), \
            patch.object(BackupService, 'restore_database', staticmethod(fake_restore)):
        with pytest.raises(Exception):
            BackupPolicyService._execute_backup(None, {'target_type': 'database', 'db_config': cfg}, 'full')
        BackupPolicyService._restore_database({'db_config': cfg}, run)

    assert seen['backup']['container'] == 'shop-db-1'
    assert seen['restore']['container'] == 'shop-db-1'


def test_release_snapshot_restore_passes_the_container(app):
    from app.services import release_phase_service
    from app.services.backup_service import BackupService
    from app.services.managed_database_service import ManagedDatabaseService
    managed = SimpleNamespace(id=7, name='shop', owner_application_id=1)
    descriptor = {'db_type': 'postgresql', 'db_name': 'shop', 'user': 'app', 'password': 'pw',
                  'host': 'localhost', 'port': None, 'container': 'shop-db-1'}
    deployment = SimpleNamespace(get_metadata=lambda: {
        'db_snapshots': [{'managed_id': 7, 'name': 'shop', 'path': '/b/shop.sql.gz'}]})
    seen = {}

    def fake_restore(path, db_type, db_name, **kwargs):
        seen.update(kwargs)
        return {'success': True}

    query = SimpleNamespace(get=lambda _id: managed)
    with app.app_context(), patch('app.models.managed_database.ManagedDatabase.query', query), \
            patch.object(ManagedDatabaseService, 'backup_descriptor', classmethod(lambda cls, m: descriptor)), \
            patch.object(BackupService, 'restore_database', staticmethod(fake_restore)):
        result = release_phase_service.restore_databases(SimpleNamespace(id=1), deployment)

    assert result['success'], result
    assert seen['container'] == 'shop-db-1'
