"""A managed database on a non-default port is dumped and restored on that
port. The port used to be dropped on the way to the client, so the dump tools
always connected to 5432/3306: the wrong server, or none at all."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest


class Spy:
    def __init__(self):
        self.cmds = []

    def __call__(self, cmd, *args, **kwargs):
        self.cmds.append(cmd)
        return {'success': True, 'output': '', 'error': '', 'returncode': 0}


def _flag(cmd, flag):
    return cmd[cmd.index(flag) + 1] if flag in cmd else None


@pytest.mark.parametrize('db_type, tool, flag', [('postgresql', 'pg_dump', '-p'), ('mysql', 'mysqldump', '-P')])
def test_backup_passes_the_port(tmp_path, db_type, tool, flag):
    from app.services import backup_service as mod
    from app.services.backup_service import BackupService
    spy = Spy()
    with patch.object(mod, 'is_command_available', lambda c: True), patch.object(mod, 'run_to_gzip', spy):
        BackupService._backup_database_internal(db_type, 'shop', str(tmp_path), {'user': 'u', 'host': '127.0.0.1', 'port': 5433})
        BackupService._backup_database_internal(db_type, 'shop', str(tmp_path), {'user': 'u', 'host': '127.0.0.1'})
    with_port, without = spy.cmds
    assert with_port[0] == tool and _flag(with_port, flag) == '5433'
    assert flag not in without


@pytest.mark.parametrize('db_type, tool, flag', [('postgresql', 'psql', '-p'), ('mysql', 'mysql', '-P')])
def test_restore_passes_the_port(tmp_path, db_type, tool, flag):
    from app.services import backup_service as mod
    from app.services.backup_service import BackupService
    dump = tmp_path / 'shop.sql.gz'
    dump.write_bytes(b'')
    spy = Spy()
    with patch.object(mod, 'is_command_available', lambda c: True), patch.object(mod, 'run_from_gzip', spy), \
            patch.object(BackupService, '_resolve_for_restore', lambda p: (p, None)):
        assert BackupService.restore_database(str(dump), db_type, 'shop', user='u', host='127.0.0.1', port=5433)['success']
        BackupService.restore_database(str(dump), db_type, 'shop', user='u', host='127.0.0.1')
    with_port, without = spy.cmds
    assert with_port[0] == tool and _flag(with_port, flag) == '5433'
    assert flag not in without


def test_backup_database_hands_the_port_to_the_dump(tmp_path):
    from app.services.backup_service import BackupService
    seen = {}

    def internal(cls, db_type, db_name, backup_dir, config):
        seen.update(config)
        return {'success': False, 'error': 'stop here'}

    with patch.object(BackupService, 'ensure_backup_dirs', classmethod(lambda cls: None)), \
            patch.object(BackupService, '_backup_database_internal', classmethod(internal)), \
            patch.object(BackupService, 'BACKUP_BASE_DIR', str(tmp_path)), \
            patch('app.services.backup_service.TelemetryService'):
        BackupService.backup_database('postgresql', 'shop', user='u', host='127.0.0.1', port=5433)
    assert seen['port'] == 5433


def test_the_managed_descriptor_carries_the_port():
    from app.services.managed_database_service import ManagedDatabaseService
    row = SimpleNamespace(engine='postgresql', name='shop', admin_username='u', admin_secret='pw', host='127.0.0.1', port=5433,
                          host_kind='host', container_ref=None)
    assert ManagedDatabaseService.backup_descriptor(row)['port'] == 5433
