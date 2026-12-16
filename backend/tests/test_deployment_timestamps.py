"""Deployment times reach the browser marked as UTC."""
import json
from datetime import datetime

from app.models.deployment import Deployment
from app.models.webhook import GitDeployment
from app.services.git_service import GitService

TIMES = ('created_at', 'build_started_at', 'build_completed_at',
         'deploy_started_at', 'deploy_completed_at')


def test_times_are_marked_as_utc(app):
    at = datetime(2026, 12, 15, 7, 13, 0)
    data = Deployment(app_id=1, version=1, **{field: at for field in TIMES}).to_dict()
    assert {data[field] for field in TIMES} == {'2026-12-15T07:13:00Z'}


def test_unset_times_stay_empty(app):
    data = Deployment(app_id=1, version=1).to_dict()
    assert all(data[field] is None for field in TIMES)


def test_webhook_deploy_times_are_marked_as_utc(app):
    # /deployments/apps/<id>/history lists these beside Deployment rows.
    fields = ('started_at', 'completed_at', 'rolled_back_at', 'created_at')
    at = datetime(2026, 12, 15, 7, 13, 0)
    data = GitDeployment(app_id=1, version=1, **{field: at for field in fields}).to_dict()
    assert {data[field] for field in fields} == {'2026-12-15T07:13:00Z'}


def test_deploy_log_entries_carry_a_time_with_an_offset(tmp_path, monkeypatch):
    log = tmp_path / 'deployments.log'
    log.write_text(json.dumps({'app_id': 1, 'started_at': '2026-12-15T07:13:00'}) + '\n'
                   + json.dumps({'app_id': 1, 'status': 'failed'}) + '\n')
    monkeypatch.setattr(GitService, 'DEPLOY_LOG', str(log))
    without_time, entry = GitService.get_deployment_history(1)
    assert 'timestamp' not in without_time
    stamp = datetime.fromisoformat(entry['timestamp'])
    assert stamp.tzinfo is not None
    assert stamp == datetime(2026, 12, 15, 7, 13, 0).astimezone()
