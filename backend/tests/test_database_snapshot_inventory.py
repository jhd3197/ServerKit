"""Database snapshots must still be usable after inventory is reloaded."""
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.backup_service import BackupService


@pytest.mark.parametrize('engine,port', [('mysql', 3311), ('postgresql', 5439)])
@pytest.mark.parametrize('encrypted', [False, True])
def test_snapshot_inventory_round_trip(tmp_path, monkeypatch, engine, port, encrypted):
    monkeypatch.setattr(BackupService, 'BACKUP_BASE_DIR', str(tmp_path))

    def finalize(path, info):
        if encrypted:
            Path(path).rename(path + '.enc')
            info.update(path=path + '.enc', encrypted=True)
        return info['path']

    def upload(path, info):
        info.update(remote_status='synced', remote_key='db/test')

    dump = tmp_path / 'fixture.gz'
    dump.write_bytes(b'fixture')
    with patch('app.services.backup_service.TelemetryService'), \
            patch.object(BackupService, '_backup_database_internal',
                         return_value={'success': True, 'path': str(dump)}), \
            patch.object(BackupService, '_finalize_backup', side_effect=finalize), \
            patch.object(BackupService, '_auto_upload', side_effect=upload):
        created = BackupService.backup_database(engine, 'shop_data', user='backup-user',
                                                password='not-for-metadata', host='db.test', port=port)
    assert created['success']
    row, = BackupService.list_backups('database')
    assert row['path'] == created['backup']['path']
    assert row['database_type'] == engine and row['database_name'] == 'shop_data'
    assert row['database_port'] == port and row['database_host'] == 'db.test'
    assert row['encrypted'] is encrypted
    assert row['remote_status'] == 'synced' and row['remote_key'] == 'db/test'
    metadata = Path(row['path'] + '.json')
    assert 'not-for-metadata' not in metadata.read_text()
    assert 'backup-user' not in metadata.read_text()
    assert BackupService.delete_backup(row['path'])['success']
    assert not metadata.exists()


def test_legacy_snapshot_does_not_guess_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(BackupService, 'BACKUP_BASE_DIR', str(tmp_path))
    BackupService.ensure_backup_dirs()
    (tmp_path / 'databases' / 'mysql_ambiguous.sql.gz').write_bytes(b'dump')
    row, = BackupService.list_backups()
    assert row['metadata_missing']
    assert 'database_name' not in row and 'database_type' not in row
    assert row['remote_status'] == 'unknown'
