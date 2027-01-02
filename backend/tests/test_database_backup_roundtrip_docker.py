"""Opt in with SERVERKIT_DOCKER_DATABASE_BACKUPS=1 and cached mysql:8.4
and postgres:16-alpine images. No published ports, host mounts, or image pulls.

Run the real backup service and gzip transport. Docker exec only places the
vendor clients on the same isolated loopback as the disposable database.
"""
import gzip
import os
from pathlib import Path
import subprocess
import time

import pytest
from cryptography.fernet import Fernet

from app.services import backup_service
from app.services.backup_service import BackupService
from app.utils import system


pytestmark = pytest.mark.skipif(
    os.environ.get('SERVERKIT_DOCKER_DATABASE_BACKUPS') != '1',
    reason='Opt in to disposable database containers with SERVERKIT_DOCKER_DATABASE_BACKUPS=1',
)
PASSWORD = 'dummy-restore-test'
HOST = '127.0.0.1'


def _docker(*args, env=None, check=True):
    return subprocess.run(
        ['docker', *args], capture_output=True, text=True, timeout=45,
        check=check, env=env,
    )


@pytest.mark.parametrize('engine', ['mysql', 'postgresql'])
def test_database_backup_reload_restore_and_read(engine, tmp_path, monkeypatch):
    mysql = engine == 'mysql'
    port = 13306 if mysql else 15432
    user = 'root' if mysql else 'postgres'
    password_var = 'MYSQL_PWD' if mysql else 'PGPASSWORD'
    initial = 'MYSQL_ROOT_PASSWORD' if mysql else 'POSTGRES_PASSWORD'
    env = {**os.environ, initial: PASSWORD, password_var: PASSWORD}
    options = (
        ['-e', 'MYSQL_DATABASE=demo_source', 'mysql:8.4', f'--port={port}']
        if mysql else
        ['-e', 'POSTGRES_DB=demo_source', 'postgres:16-alpine', '-p', str(port)]
    )
    container = _docker('run', '--rm', '-d', '--network', 'none', '--pull=never',
                        '-e', initial, *options, env=env).stdout.strip()
    try:
        def execute(database, sql, check=True):
            client = (
                ['mysql', '-N', '-B', '-u', user, '-h', HOST, '-P', str(port), database, '-e', sql]
                if mysql else
                ['psql', '-At', '-v', 'ON_ERROR_STOP=1', '-U', user, '-h', HOST,
                 '-p', str(port), '-d', database, '-c', sql]
            )
            return _docker('exec', '-e', password_var, container, *client, env=env, check=check)

        deadline = time.monotonic() + 90
        while True:
            ready = execute('demo_source', 'SELECT 1', check=False)
            if ready.returncode == 0:
                break
            if time.monotonic() >= deadline:
                pytest.fail(f'{engine} startup failed: {ready.stderr}')
            time.sleep(1)

        execute('demo_source', 'CREATE DATABASE demo_scratch')
        execute('demo_source', 'CREATE TABLE sample (id INTEGER PRIMARY KEY, label VARCHAR(30))')
        execute('demo_source', "INSERT INTO sample VALUES (17, 'before-backup')")

        def in_container(stream):
            def transfer(command, filename, *, env, **kwargs):
                assert env[password_var] == PASSWORD
                return stream(['docker', 'exec', '-i', '-e', password_var, container, *command],
                              filename, env=env, timeout=60, **kwargs)
            return transfer

        monkeypatch.setattr(backup_service, 'is_command_available', lambda _: True)
        monkeypatch.setattr(backup_service, 'run_to_gzip', in_container(system.run_to_gzip))
        monkeypatch.setattr(backup_service, 'run_from_gzip', in_container(system.run_from_gzip))
        monkeypatch.setattr(backup_service.TelemetryService, 'emit', lambda **kwargs: None)
        monkeypatch.setattr(BackupService, 'BACKUP_BASE_DIR', str(tmp_path))
        monkeypatch.setattr(BackupService, '_auto_upload', lambda *_: None)
        monkeypatch.setattr(BackupService, 'get_config', lambda: {'encrypt_backups': True})
        monkeypatch.setenv('SERVERKIT_ENCRYPTION_KEY', Fernet.generate_key().decode())

        result = BackupService.backup_database(
            engine, 'demo_source', user=user, password=PASSWORD, host=HOST, port=port,
        )
        assert result['success'], result.get('error')
        execute('demo_source', "UPDATE sample SET label = 'after-backup' WHERE id = 17")

        # Re-list from disk, ignoring the transient create response.
        [archive] = BackupService.list_backups('database')
        assert archive['encrypted'] and not archive['metadata_missing']
        assert archive['database_name'] == 'demo_source'
        assert archive['database_type'] == engine
        assert archive['database_host'] == HOST
        assert archive['database_port'] == port
        assert PASSWORD not in Path(archive['path'] + '.json').read_text()
        restored = BackupService.restore_database(
            archive['path'], archive['database_type'], 'demo_scratch', user=user,
            password=PASSWORD, host=archive['database_host'], port=archive['database_port'],
        )
        assert restored['success'], restored.get('error')
        read = 'SELECT label FROM sample WHERE id = 17'
        assert execute('demo_scratch', read).stdout.strip() == 'before-backup'
        assert execute('demo_source', read).stdout.strip() == 'after-backup'
    finally:
        _docker('stop', '--time', '5', container)


def _start_database(engine):
    """A disposable database with no network at all: only `docker exec` can
    reach it. Returns (container, user, password env var, execute)."""
    mysql = engine == 'mysql'
    user = 'root' if mysql else 'postgres'
    password_var = 'MYSQL_PWD' if mysql else 'PGPASSWORD'
    initial = 'MYSQL_ROOT_PASSWORD' if mysql else 'POSTGRES_PASSWORD'
    env = {**os.environ, initial: PASSWORD, password_var: PASSWORD}
    image = (['-e', 'MYSQL_DATABASE=demo_source', 'mysql:8.4'] if mysql else
             ['-e', 'POSTGRES_DB=demo_source', 'postgres:16-alpine'])
    container = _docker('run', '--rm', '-d', '--network', 'none', '--pull=never',
                        '-e', initial, *image, env=env).stdout.strip()

    def execute(database, sql, check=True):
        # Over TCP: both images initialise with a temporary, socket-only server
        # and then restart, so a socket probe can pass just before it goes away.
        client = (['mysql', '-N', '-B', '-u', user, '-h', HOST, database, '-e', sql] if mysql else
                  ['psql', '-At', '-v', 'ON_ERROR_STOP=1', '-U', user, '-h', HOST,
                   '-d', database, '-c', sql])
        return _docker('exec', '-e', password_var, container, *client, env=env, check=check)

    deadline = time.monotonic() + 90
    while execute('demo_source', 'SELECT 1', check=False).returncode != 0:
        if time.monotonic() >= deadline:
            _docker('stop', '--time', '5', container, check=False)
            pytest.fail(f'{engine} startup failed')
        time.sleep(1)
    return container, user, execute


@pytest.mark.parametrize('engine', ['mysql', 'postgresql'])
def test_container_database_backup_and_restore_through_docker_exec(engine, tmp_path, monkeypatch):
    """`container=` dumps and restores inside the database's own container:
    no published port, no client on the host, no transport stubbing here."""
    container, user, execute = _start_database(engine)
    try:
        execute('demo_source', 'CREATE DATABASE demo_scratch')
        execute('demo_source', 'CREATE TABLE sample (id INTEGER PRIMARY KEY, label VARCHAR(30))')
        execute('demo_source', "INSERT INTO sample VALUES (17, 'before-backup')")

        monkeypatch.setattr(backup_service.TelemetryService, 'emit', lambda **kwargs: None)
        monkeypatch.setattr(BackupService, 'BACKUP_BASE_DIR', str(tmp_path))
        monkeypatch.setattr(BackupService, '_auto_upload', lambda *_: None)
        monkeypatch.setattr(BackupService, 'get_config', lambda: {'encrypt_backups': False})

        result = BackupService.backup_database(
            engine, 'demo_source', user=user, password=PASSWORD, container=container,
        )
        assert result['success'], result.get('error')
        execute('demo_source', "UPDATE sample SET label = 'after-backup' WHERE id = 17")

        [archive] = BackupService.list_backups('database')
        assert archive['database_container'] == container
        restored = BackupService.restore_database(
            archive['path'], engine, 'demo_scratch', user=user, password=PASSWORD,
            container=archive['database_container'],
        )
        assert restored['success'], restored.get('error')
        read = 'SELECT label FROM sample WHERE id = 17'
        assert execute('demo_scratch', read).stdout.strip() == 'before-backup'
        assert execute('demo_source', read).stdout.strip() == 'after-backup'
    finally:
        _docker('stop', '--time', '5', container, check=False)


def test_postgres_restore_replaces_the_database_it_was_taken_from(tmp_path, monkeypatch):
    """Restoring over a database that still has its tables brings the backup's
    rows back, and a restore that can't finish fails and changes nothing."""
    container, user, execute = _start_database('postgresql')
    try:
        execute('demo_source', 'CREATE TABLE parent (id INTEGER PRIMARY KEY, label VARCHAR(30))')
        execute('demo_source', 'CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent)')
        execute('demo_source', "INSERT INTO parent VALUES (1, 'before-backup'), (2, 'deleted-later')")
        execute('demo_source', 'INSERT INTO child VALUES (1, 1)')

        monkeypatch.setattr(backup_service.TelemetryService, 'emit', lambda **kwargs: None)
        monkeypatch.setattr(BackupService, 'BACKUP_BASE_DIR', str(tmp_path))
        monkeypatch.setattr(BackupService, '_auto_upload', lambda *_: None)
        monkeypatch.setattr(BackupService, 'get_config', lambda: {'encrypt_backups': False})

        result = BackupService.backup_database(
            'postgresql', 'demo_source', user=user, password=PASSWORD, container=container)
        assert result['success'], result.get('error')

        def restore():
            return BackupService.restore_database(
                result['backup']['path'], 'postgresql', 'demo_source', user=user,
                password=PASSWORD, container=container)

        execute('demo_source', "UPDATE parent SET label = 'after-backup' WHERE id = 1")
        execute('demo_source', 'DELETE FROM parent WHERE id = 2')
        execute('demo_source', "INSERT INTO parent VALUES (3, 'added-later')")
        read = 'SELECT id, label FROM parent ORDER BY id'

        restored = restore()
        assert restored['success'], restored.get('error')
        assert execute('demo_source', read).stdout.split() == ['1|before-backup', '2|deleted-later']

        # A table made after the backup still points at parent, so parent can't be dropped.
        execute('demo_source', 'CREATE TABLE newer (parent_id INTEGER REFERENCES parent)')
        execute('demo_source', "UPDATE parent SET label = 'after-backup' WHERE id = 1")
        failed = restore()
        assert not failed['success']
        assert 'parent' in failed['error']
        assert execute('demo_source', read).stdout.split() == ['1|after-backup', '2|deleted-later']
    finally:
        _docker('stop', '--time', '5', container, check=False)


def test_postgres_restore_as_a_user_who_does_not_own_the_extension(tmp_path, monkeypatch):
    """The app's user can restore when a superuser installed an extension, and
    a dump from pg_dump 17+ goes into this PostgreSQL 16."""
    container, user, execute = _start_database('postgresql')
    try:
        execute('demo_source', 'CREATE ROLE app_user LOGIN')
        execute('demo_source', 'CREATE DATABASE app_source OWNER app_user')
        execute('demo_source', 'CREATE DATABASE app_empty OWNER app_user')
        for database in ('app_source', 'app_empty'):
            execute(database, 'CREATE EXTENSION pgcrypto')
        execute('app_source', 'CREATE TABLE sample (id INTEGER PRIMARY KEY, label VARCHAR(40))')
        execute('app_source', 'ALTER TABLE sample OWNER TO app_user')
        execute('app_source', "INSERT INTO sample VALUES (1, 'SET transaction_timeout = 0;')")

        monkeypatch.setattr(backup_service.TelemetryService, 'emit', lambda **kwargs: None)
        monkeypatch.setattr(BackupService, 'BACKUP_BASE_DIR', str(tmp_path))
        monkeypatch.setattr(BackupService, '_auto_upload', lambda *_: None)
        monkeypatch.setattr(BackupService, 'get_config', lambda: {'encrypt_backups': False})

        result = BackupService.backup_database(
            'postgresql', 'app_source', user='app_user', password=PASSWORD, container=container)
        assert result['success'], result.get('error')
        path = result['backup']['path']
        # PostgreSQL 16's pg_dump doesn't write this line; 17 and newer do.
        with gzip.open(path, 'rb') as dump:
            sql = dump.read()
        sql = sql.replace(b'SET lock_timeout = 0;\n',
                          b'SET lock_timeout = 0;\nSET transaction_timeout = 0;\n', 1)
        assert sql.count(b'\nSET transaction_timeout = 0;\n') == 1
        with gzip.open(path, 'wb') as dump:
            dump.write(sql)

        execute('app_source', "UPDATE sample SET label = 'after-backup'")
        for database in ('app_source', 'app_empty'):
            restored = BackupService.restore_database(
                path, 'postgresql', database, user='app_user', password=PASSWORD,
                container=container)
            assert restored['success'], restored.get('error')
            assert execute(database, 'SELECT label FROM sample').stdout.strip() == (
                'SET transaction_timeout = 0;')
            assert execute(database, "SELECT count(*) FROM pg_extension WHERE extname = 'pgcrypto'"
                           ).stdout.strip() == '1'
    finally:
        _docker('stop', '--time', '5', container, check=False)
