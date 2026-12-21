"""Plan 30 Phase 4 — offsite verification sampling + honest shallow-verify labels.

Deterministic single-run sampling (bounded monthly egress, reproducible for a
seed) plus the shallow HEAD/size/ETag compare that records an honest evidence
label — ``checksum`` where a single-part ETag confirms content, ``size_only``
where a multipart ETag can only confirm size.
"""
from datetime import datetime, timedelta

import pytest

from app import db
from app.services.backup_policy_service import BackupPolicyService
from app.services.backup_offsite_service import BackupOffsiteService


def test_sample_one_is_deterministic(app):
    from app.models.backup_run import BackupRun
    with app.app_context():
        policy = BackupPolicyService.get_or_create_policy(
            'files', 9801, target_meta={'paths': ['/x']})
        runs = []
        for i in range(5):
            r = BackupRun(policy_id=policy.id, kind='full', status='success',
                          started_at=datetime.utcnow() - timedelta(days=i))
            db.session.add(r)
            db.session.commit()
            runs.append(r)

        # Same seed -> same pick (reproducible, so the monthly egress is bounded
        # AND testable).
        pick_a = BackupOffsiteService._sample_one(runs, seed=3)
        pick_b = BackupOffsiteService._sample_one(runs, seed=3)
        assert pick_a.id == pick_b.id

        # Across many seeds the sampler spreads over the set (not a constant).
        picks = {BackupOffsiteService._sample_one(runs, seed=s).id for s in range(20)}
        assert len(picks) > 1

        # No candidates -> no pick.
        assert BackupOffsiteService._sample_one([], seed=1) is None


@pytest.mark.parametrize('md5_match, verified, evidence', [
    (None, True, 'size_only'), (True, True, 'checksum'), (False, False, 'error'),
])
def test_shallow_verify_evidence(app, monkeypatch, md5_match, verified, evidence):
    from app.models.backup_run import BackupRun
    from app.services.storage_provider_service import StorageProviderService

    policy = BackupPolicyService.get_or_create_policy('files', 9802)
    run = BackupRun(policy_id=policy.id, kind='full', status='success', remote_key='files')
    db.session.add(run)
    db.session.commit()
    monkeypatch.setattr(StorageProviderService, 'verify_file', lambda *args: {
        'verified': verified, 'md5_match': md5_match, 'size_match': True})
    result = BackupPolicyService.verify_run(policy, run.id)
    assert result['evidence'] == evidence
    assert run.get_metadata()['offsite']['evidence'] == evidence
    assert run.verified is verified


@pytest.mark.usefixtures('registered_job_handlers')
@pytest.mark.parametrize('fail, expected', [
    ('upload', 'upload_failed'), ('verification', 'verification_failed'), (None, 'verified'),
])
def test_policy_offsite_failure_preserves_local_backup(
        app, monkeypatch, tmp_path, fail, expected):
    from types import SimpleNamespace
    from app.models.backup_run import BackupRun
    from app.services.backup_alert_service import BackupAlertService
    from app.services.backup_cost_service import BackupCostService
    from app.services.backup_policy_service import RemoteCopyError
    from app.services.backup_service import BackupService
    from app.services.storage_provider_service import StorageProviderService

    source = tmp_path / 'payload'
    source.write_text('contents')
    monkeypatch.setattr(BackupService, 'BACKUP_BASE_DIR', str(tmp_path / 'backups'))
    monkeypatch.setattr(BackupService, '_auto_upload', lambda *args: None)
    monkeypatch.setattr(BackupService, '_finalize_backup', lambda path, info: path)
    monkeypatch.setattr(BackupCostService, 'configured_remote_provider', lambda: 's3')
    monkeypatch.setattr(StorageProviderService, 'get_config', lambda: {
        'provider': 's3', 's3': {'bucket': 'fixture'}})
    policy = BackupPolicyService.get_or_create_policy(
        'files', 9803, target_meta={'paths': [str(source)]})
    BackupPolicyService.update_policy(policy, {'remote_copy': True})
    sent = []
    monkeypatch.setattr(BackupAlertService, '_get_state', lambda key: None)
    monkeypatch.setattr(BackupAlertService, '_set_state', lambda *args: None)
    monkeypatch.setattr(BackupAlertService, '_notify', lambda event, *args, **kw: sent.append(event))
    monkeypatch.setattr(BackupPolicyService, '_notify', lambda event, *args: sent.append(event))
    monkeypatch.setattr(StorageProviderService, 'upload_file', lambda path, key: {
        'success': fail != 'upload', 'remote_key': key})
    monkeypatch.setattr(StorageProviderService, 'verify_file', lambda *args: {
        'verified': fail != 'verification', 'md5_match': True})
    job = SimpleNamespace(id='policy-job', get_payload=lambda: {'policy_id': policy.id})
    if fail:
        with pytest.raises(RemoteCopyError, match='Local backup saved'):
            BackupPolicyService.run_backup_policy_job(job)
        assert sent == ['backup.verify_failed']
        assert policy.last_status == 'degraded'
    else:
        BackupPolicyService.run_backup_policy_job(job)
        assert sent == ['backup.completed']
        assert policy.last_status == 'success'
    run = BackupRun.query.filter_by(policy_id=policy.id).one()
    assert run.status == 'success'
    assert run.verify_level == 'hashed'
    assert run.get_metadata()['offsite']['status'] == expected
    assert run.verified == (fail is None)
    assert run.checksum_sha256
    assert len(list(tmp_path.rglob('*.manifest.json'))) == 1
    if fail:
        from app.jobs import registry
        from app.jobs.models import Job
        from app.services.doctor_service import DoctorService
        assert DoctorService._backup_unverified_check(policy)['status'] == 'fail'
        retry = Job.query.filter_by(kind='backup.offsite.retry').one()
        assert retry.get_payload()['run_id'] == run.id
        uploads = []
        monkeypatch.setattr(BackupAlertService, '_get_state', lambda key: 'failed')
        monkeypatch.setattr(StorageProviderService, 'upload_file', lambda path, key: (
            uploads.append(path) or {'success': True, 'remote_key': key}))
        monkeypatch.setattr(StorageProviderService, 'verify_file', lambda *args: {
            'verified': True, 'md5_match': True})
        assert registry.get(retry.kind)(retry)['verified']
        assert registry.get(retry.kind)(retry)['skipped']
        assert len(uploads) == (1 if fail == 'upload' else 0)
        assert policy.last_status == 'success'
        assert sent == ['backup.verify_failed', 'backup.verify_recovered']
        assert DoctorService._backup_unverified_check(policy)['status'] == 'ok'
        assert BackupRun.query.filter_by(policy_id=policy.id).count() == 1
