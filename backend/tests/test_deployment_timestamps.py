"""Deployment times reach the browser marked as UTC."""
from datetime import datetime

from app.models.deployment import Deployment

TIMES = ('created_at', 'build_started_at', 'build_completed_at',
         'deploy_started_at', 'deploy_completed_at')


def test_times_are_marked_as_utc(app):
    at = datetime(2026, 12, 15, 7, 13, 0)
    data = Deployment(app_id=1, version=1, **{field: at for field in TIMES}).to_dict()
    assert {data[field] for field in TIMES} == {'2026-12-15T07:13:00Z'}


def test_unset_times_stay_empty(app):
    data = Deployment(app_id=1, version=1).to_dict()
    assert all(data[field] is None for field in TIMES)
