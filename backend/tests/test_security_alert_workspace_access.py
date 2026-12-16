"""Security alerts follow their server's workspace.

The fleet-wide alert routes carry no server id in the path, so the workspace
check on `<server_id>` routes never reached them: any account could list and
count every workspace's alerts (the GHSA-qcjj-hf95-6rgw shape), and any
developer could acknowledge or resolve them (the GHSA-m72h-hc66-5jwx shape).

Each refusal has its control: members still see and handle their own.
"""
import pytest

from factories import headers_for, make_server, make_user

BASE = '/api/v1/servers/security/alerts'


@pytest.fixture
def alerts(app):
    from app import db
    from app.models.security_alert import SecurityAlert
    from app.services.workspace_service import WorkspaceService
    admin = make_user(db, 'sa_admin', 'admin')
    member = make_user(db, 'sa_member', 'developer')
    read_only = make_user(db, 'sa_ro', 'developer')
    outsider = make_user(db, 'sa_outsider', 'developer')
    ws = WorkspaceService.create_workspace({'name': 'SA-Tenant'}, admin.id)
    WorkspaceService.add_member(ws.id, member.id)
    WorkspaceService.add_member(ws.id, read_only.id, role='viewer')
    server = make_server(db, name='sa-tenant-box', workspace_id=ws.id)
    on_server = SecurityAlert.create_alert(
        'auth_failure', severity='critical', server_id=server.id,
        source_ip='203.0.113.7', details={'marker': 'sa-tenant-detail'})
    panel_wide = SecurityAlert.create_alert(
        'new_ip', severity='warning', source_ip='198.51.100.9',
        details={'marker': 'sa-panel-detail'})
    return {'admin': admin.id, 'member': member.id, 'read_only': read_only.id,
            'outsider': outsider.id, 'server': server.id,
            'on_server': on_server.id, 'panel_wide': panel_wide.id}


def _status(alert_id):
    from app import db
    from app.models.security_alert import SecurityAlert
    db.session.expire_all()
    return SecurityAlert.query.get(alert_id).status


def test_outsider_reads_no_foreign_alerts(client, alerts):
    headers = headers_for(alerts['outsider'])
    listing = client.get(BASE, headers=headers)
    assert listing.status_code == 200
    body = listing.get_data(as_text=True)
    for needle in ('sa-tenant-box', 'sa-tenant-detail', '203.0.113.7',
                   'sa-panel-detail', '198.51.100.9'):
        assert needle not in body
    assert client.get(f'{BASE}/counts', headers=headers).get_json()['total'] == 0
    scoped = client.get(f"{BASE}/counts?server_id={alerts['server']}", headers=headers)
    assert scoped.get_json()['total'] == 0


@pytest.mark.parametrize('action', ['acknowledge', 'resolve'])
@pytest.mark.parametrize('which', ['on_server', 'panel_wide'])
def test_outsider_cannot_act_on_a_foreign_alert(client, alerts, action, which):
    resp = client.post(f'{BASE}/{alerts[which]}/{action}', json={},
                       headers=headers_for(alerts['outsider']))
    assert resp.status_code == 404
    assert _status(alerts[which]) == 'open'


@pytest.mark.parametrize('action', ['acknowledge', 'resolve'])
def test_workspace_viewer_reads_but_cannot_act(client, alerts, action):
    headers = headers_for(alerts['read_only'])
    assert 'sa-tenant-detail' in client.get(BASE, headers=headers).get_data(as_text=True)
    resp = client.post(f"{BASE}/{alerts['on_server']}/{action}", json={}, headers=headers)
    assert resp.status_code == 403
    assert _status(alerts['on_server']) == 'open'


# ----------------------------------------------------------------- controls

def test_member_sees_and_handles_their_workspace_alert(client, alerts):
    headers = headers_for(alerts['member'])
    rows = client.get(BASE, headers=headers).get_json()
    assert [row['id'] for row in rows] == [alerts['on_server']]
    assert client.get(f'{BASE}/counts', headers=headers).get_json()['total'] == 1
    resp = client.post(f"{BASE}/{alerts['on_server']}/acknowledge", json={}, headers=headers)
    assert resp.status_code == 200 and _status(alerts['on_server']) == 'acknowledged'
    resp = client.post(f"{BASE}/{alerts['on_server']}/resolve", json={}, headers=headers)
    assert resp.status_code == 200 and _status(alerts['on_server']) == 'resolved'


def test_admin_sees_and_handles_everything(client, alerts):
    headers = headers_for(alerts['admin'])
    ids = {row['id'] for row in client.get(BASE, headers=headers).get_json()}
    assert {alerts['on_server'], alerts['panel_wide']} <= ids
    assert client.get(f'{BASE}/counts', headers=headers).get_json()['total'] >= 2
    resp = client.post(f"{BASE}/{alerts['panel_wide']}/resolve", json={}, headers=headers)
    assert resp.status_code == 200 and _status(alerts['panel_wide']) == 'resolved'
