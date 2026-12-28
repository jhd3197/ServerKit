"""GHSA-86r4-whpw-5qjq: /api/v1/telemetry answered any account with the whole
event stream, the audit copies included. A non-admin now reads the events of
their workspaces and the ones they caused, on every route that reads events.
"""
import pytest

from app.models.system_event import SystemEvent
from app.services.telemetry_service import TelemetryService
from factories import headers_for, make_application, make_user


@pytest.fixture
def stream(app, db_session, scoping_rbac):
    """One event of each kind that matters, named by its event type."""
    actor = make_user(db_session, 'tv_actor', 'viewer')
    emit = TelemetryService.emit
    events = {
        'theirs': emit('deployment', 'tv.workspace', workspace_id=scoping_rbac.ws_id,
                       correlation_id='tv'),
        'caused': emit('backup', 'tv.caused', actor_user_id=actor.id, correlation_id='tv'),
        'unowned': emit('notification', 'tv.unowned', correlation_id='tv'),
        'audit': emit('audit', 'tv.audit', actor_user_id=actor.id,
                      workspace_id=scoping_rbac.ws_id, correlation_id='tv'),
    }
    return {'ids': {name: event.id for name, event in events.items()},
            'readers': {'admin': scoping_rbac.admin, 'member': scoping_rbac.member,
                        'viewer': scoping_rbac.viewer, 'foreign': scoping_rbac.foreign,
                        'actor': headers_for(actor)}}


@pytest.mark.parametrize('who, sees', [
    ('admin', {'tv.workspace', 'tv.caused', 'tv.unowned', 'tv.audit'}),
    ('member', {'tv.workspace'}),
    ('viewer', {'tv.workspace'}),
    ('actor', {'tv.caused'}),
    ('foreign', set()),
])
def test_every_event_route_shows_the_same_events(client, stream, who, sees):
    def get(path):
        resp = client.get(f'/api/v1/telemetry{path}', headers=stream['readers'][who])
        assert resp.status_code == 200, path
        return resp.get_json()

    def ours(names):
        return {name for name in names if name.startswith('tv.')}

    assert ours(e['event_type'] for e in get('/events?per_page=100')['events']) == sees
    assert ours(e['event_type'] for e in get('/events/by-correlation/tv')['events']) == sees
    assert ours(get('/event-types')['event_types']) == sees
    stats = get('/stats')
    assert ours(row['event_type'] for row in stats['recent_event_types']) == sees
    if who != 'admin':
        assert stats['total'] == len(sees)
        assert len(get('/sources')['sources']) == len(sees)

    kinds = {'theirs': 'tv.workspace', 'caused': 'tv.caused',
             'unowned': 'tv.unowned', 'audit': 'tv.audit'}
    for name, event_id in stream['ids'].items():
        resp = client.get(f'/api/v1/telemetry/events/{event_id}', headers=stream['readers'][who])
        assert resp.status_code == (200 if kinds[name] in sees else 404), name


def test_deployment_events_carry_their_owner(app, db_session, scoping_rbac):
    """Without an owner on the event, nobody but an admin would find it."""
    from app.models.deployment_job import DeploymentJob
    from app.services.deployment_runner import DeploymentPlanRunner
    requester = make_user(db_session, 'tv_requester')
    service = make_application(db_session, name='tv-app', user_id=requester.id,
                               workspace_id=scoping_rbac.ws_id)
    for job_id, app_id, workspace_id in (('tv-owned', service.id, scoping_rbac.ws_id),
                                         ('tv-no-app', None, None)):
        job = DeploymentJob(id=job_id, kind='custom', app_id=app_id, requested_by=requester.id)
        job.set_plan({'steps': []})
        db_session.session.add(job)
        db_session.session.commit()
        DeploymentPlanRunner(job).run()
        events = SystemEvent.query.filter_by(resource_id=job_id).all()
        assert events
        assert {(e.actor_user_id, e.workspace_id) for e in events} == {(requester.id, workspace_id)}
