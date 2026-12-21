"""Opt in with SERVERKIT_DOCKER_DATABASE_BACKUPS=1 and cached mysql:8.4
and postgres:16-alpine images. No published ports, host mounts, or image pulls.

Run the real backup service and gzip transport. Docker exec only places the
vendor clients on the same isolated loopback as the disposable database.
"""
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
            def transfer(command, filename, *, env):
                assert env[password_var] == PASSWORD
                return stream(['docker', 'exec', '-i', '-e', password_var, container, *command],
                              filename, env=env, timeout=60)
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
