"""Restore decisions use the real job handler and history, with target writes mocked."""
import gzip
import tarfile
from unittest.mock import Mock

import pytest

from app import db
from app.models.backup_run import BackupRun
from app.services.backup_artifacts import require_readable_dump, require_safety_copy
from app.services.backup_policy_service import BackupPolicyError, BackupPolicyService as Policies


@pytest.fixture
def restore(app, monkeypatch):
    policy = Policies.get_or_create_policy('database', 272)
    run = BackupRun(policy_id=policy.id, kind='full', status='success')
    db.session.add(run)
    db.session.commit()
    job = Mock()
    job.get_payload.return_value = {'run_id': run.id, 'policy_id': policy.id}
    monkeypatch.setattr(Policies, '_resolve_target', Mock(return_value={
        'name': 'site', 'target_type': 'database',
    }))
    for method in ('_execute_backup', '_restore_database', '_notify'):
        monkeypatch.setattr(Policies, method, Mock())
    return job


@pytest.mark.parametrize('fault', ['error', 'missing', 'empty', 'truncated'])
def test_safety_copy_failure_stops_restore_and_closes_history(restore, tmp_path, fault):
    path = tmp_path / 'backup.sql.gz'
    if fault == 'error':
        Policies._execute_backup.side_effect = OSError('storage offline')
    else:
        if fault == 'empty':
            path.write_bytes(gzip.compress(b''))
        elif fault == 'truncated':
            path.write_bytes(gzip.compress(b'SELECT 1;')[:-3])
        Policies._execute_backup.return_value = (str(path), 200, {'primary_archive': str(path)})

    with pytest.raises(BackupPolicyError, match='Safety backup failed'):
        Policies.run_restore_job(restore)

    Policies._restore_database.assert_not_called()
    failed = BackupRun.query.filter_by(status='failed').one()
    assert failed.get_metadata()['safety'] is True
    assert failed.finished_at and failed.error_message
    assert not BackupRun.query.filter_by(status='running').count()
    assert Policies._notify.call_args.args[0] == 'restore.failed'


@pytest.mark.parametrize('enabled', [True, False])
def test_restore_after_readable_copy_or_explicit_opt_out(restore, tmp_path, enabled):
    restore.get_payload.return_value['safety_backup'] = enabled
    path = tmp_path / 'backup.sql.gz'
    path.write_bytes(gzip.compress(b'SELECT 1;'))
    Policies._execute_backup.return_value = (str(path), path.stat().st_size, {})
    assert Policies.run_restore_job(restore)['status'] == 'success'
    assert Policies._execute_backup.call_count == int(enabled)
    Policies._restore_database.assert_called_once()
    assert BackupRun.query.filter_by(status='success').count() == 1 + int(enabled)


def test_site_backup_requires_both_readable_artifacts(tmp_path):
    archive = tmp_path / 'html.tar.gz'
    content = tmp_path / 'index.php'
    content.write_text('ok')
    with tarfile.open(archive, 'w:gz') as tar:
        tar.add(content, arcname='index.php')
    meta = {'primary_archive': str(archive)}
    with pytest.raises(ValueError, match='missing'):
        require_safety_copy('wordpress_site', tmp_path, meta)
    sql = tmp_path / 'database.sql'
    sql.write_bytes(b'SELECT 1;')
    assert require_readable_dump(sql) == 9
    require_safety_copy('wordpress_site', tmp_path, meta)
    archive.write_bytes(archive.read_bytes()[:-4])
    with pytest.raises(ValueError, match='unreadable'):
        require_safety_copy('wordpress_site', tmp_path, meta)
