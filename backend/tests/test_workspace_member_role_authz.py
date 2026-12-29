"""GHSA-vcv8-q66x-xwg8: a workspace admin could set any member's role to
anything, so they could make themselves owner, demote the only owner, and
store role strings the panel does not know.

Each refusal has its control: admins still manage the roles below their own,
owners still manage everyone.
"""
import pytest

from factories import headers_for, make_user


@pytest.fixture
def team(app):
    """A workspace whose only owner is alice; bob and dave are admins, carol a
    member. The panel admin who created it has left. Erin is not in it, but
    alice and bob know them from another one."""
    from app import db
    from app.models.workspace import WorkspaceMember
    from app.services.workspace_service import WorkspaceService
    root = make_user(db, 'vcv8_root', 'admin')
    users = {name: make_user(db, f'vcv8_{name}', 'developer')
             for name in ('alice', 'bob', 'carol', 'dave', 'erin')}
    ws = WorkspaceService.create_workspace({'name': 'VCV8'}, root.id)
    for name, role in (('alice', 'owner'), ('bob', 'admin'),
                       ('carol', 'member'), ('dave', 'admin')):
        WorkspaceService.add_member(ws.id, users[name].id, role=role)
    other = WorkspaceService.create_workspace({'name': 'VCV8 other'}, root.id)
    for name in ('alice', 'bob', 'erin'):
        WorkspaceService.add_member(other.id, users[name].id, role='member')
    creator = WorkspaceMember.query.filter_by(workspace_id=ws.id, user_id=root.id).one()
    WorkspaceService.remove_member(creator.id)
    members = {name: WorkspaceMember.query.filter_by(
        workspace_id=ws.id, user_id=users[name].id).one().id
        for name in ('alice', 'bob', 'carol', 'dave')}
    return {'ws': ws.id, 'root': root.id, 'members': members,
            'users': {name: user.id for name, user in users.items()}}


def _role(member_id):
    from app import db
    from app.models.workspace import WorkspaceMember
    db.session.expire_all()
    member = WorkspaceMember.query.get(member_id)
    return member.role if member else None


def _set_role(client, team, actor, target, role):
    actor_id = team['root'] if actor == 'root' else team['users'][actor]
    return client.put(f"/api/v1/workspaces/members/{team['members'][target]}/role",
                      json={'role': role}, headers=headers_for(actor_id))


@pytest.mark.parametrize('target,role', [
    ('bob', 'owner'),       # the reported call: promote yourself to owner
    ('alice', 'viewer'),    # ...then demote the real owner
    ('alice', 'admin'),
    ('dave', 'member'),     # another admin is a peer, not a subordinate
    ('carol', 'admin'),     # may not hand out their own rank
    ('carol', 'owner'),
])
def test_workspace_admin_cannot_change_roles_at_or_above_their_own(client, team, target, role):
    before = _role(team['members'][target])
    resp = _set_role(client, team, 'bob', target, role)
    assert resp.status_code == 403
    assert _role(team['members'][target]) == before


def test_admin_cannot_take_over_and_archive(client, team):
    """The reported chain end to end: no step of it succeeds."""
    assert _set_role(client, team, 'bob', 'bob', 'owner').status_code == 403
    resp = client.post(f"/api/v1/workspaces/{team['ws']}/archive",
                       headers=headers_for(team['users']['bob']))
    assert resp.status_code == 403
    resp = client.put(f"/api/v1/workspaces/{team['ws']}", json={'description': 'still mine'},
                      headers=headers_for(team['users']['alice']))
    assert resp.status_code == 200


@pytest.mark.parametrize('role', ['owner', 'admin'])
def test_workspace_admin_cannot_add_a_member_at_or_above_their_own_rank(client, team, role):
    from app.services.workspace_service import WorkspaceService
    resp = client.post(f"/api/v1/workspaces/{team['ws']}/members",
                       json={'user_id': team['users']['erin'], 'role': role},
                       headers=headers_for(team['users']['bob']))
    assert resp.status_code == 403
    assert WorkspaceService.get_user_role(team['ws'], team['users']['erin']) is None


@pytest.mark.parametrize('target', ['alice', 'dave'])
def test_workspace_admin_cannot_remove_an_owner_or_another_admin(client, team, target):
    from app.services.workspace_service import WorkspaceService
    # A second owner, so the last-owner rule is not what refuses this.
    WorkspaceService.add_member(team['ws'], team['users']['erin'], role='owner')
    resp = client.delete(f"/api/v1/workspaces/members/{team['members'][target]}",
                         headers=headers_for(team['users']['bob']))
    assert resp.status_code == 403
    assert _role(team['members'][target]) is not None


@pytest.mark.parametrize('actor', ['alice', 'root'])
def test_unknown_roles_are_refused(client, team, actor):
    for bad in ('VF0-SK-WSROLE-9c2e', ['owner'], {'role': 'owner'}):
        assert _set_role(client, team, actor, 'carol', bad).status_code == 400
        assert _role(team['members']['carol']) == 'member'
    actor_id = team['root'] if actor == 'root' else team['users'][actor]
    resp = client.post(f"/api/v1/workspaces/{team['ws']}/members",
                       json={'user_id': team['users']['erin'], 'role': 'superuser'},
                       headers=headers_for(actor_id))
    assert resp.status_code == 400


@pytest.mark.parametrize('actor', ['alice', 'root'])
def test_the_last_owner_cannot_be_demoted(client, team, actor):
    resp = _set_role(client, team, actor, 'alice', 'admin')
    assert resp.status_code == 400
    assert _role(team['members']['alice']) == 'owner'


def test_a_plain_member_changes_nothing(client, team):
    assert _set_role(client, team, 'carol', 'bob', 'viewer').status_code == 403
    assert _set_role(client, team, 'carol', 'carol', 'owner').status_code == 403
    assert _set_role(client, team, 'erin', 'carol', 'viewer').status_code == 403
    assert (_role(team['members']['bob']), _role(team['members']['carol'])) == ('admin', 'member')


# ----------------------------------------------------------------- controls

def test_workspace_admin_still_manages_members_and_viewers(client, team):
    from app.services.workspace_service import WorkspaceService
    bob = headers_for(team['users']['bob'])
    assert _set_role(client, team, 'bob', 'carol', 'viewer').status_code == 200
    assert _role(team['members']['carol']) == 'viewer'
    assert _set_role(client, team, 'bob', 'carol', 'member').status_code == 200
    resp = client.post(f"/api/v1/workspaces/{team['ws']}/members",
                       json={'user_id': team['users']['erin']}, headers=bob)
    assert resp.status_code == 201 and resp.get_json()['role'] == 'member'
    resp = client.delete(f"/api/v1/workspaces/members/{team['members']['carol']}", headers=bob)
    assert resp.status_code == 200
    assert WorkspaceService.get_user_role(team['ws'], team['users']['carol']) is None


def test_workspace_admin_can_step_down_and_leave(client, team):
    assert _set_role(client, team, 'bob', 'bob', 'member').status_code == 200
    assert _role(team['members']['bob']) == 'member'
    resp = client.delete(f"/api/v1/workspaces/members/{team['members']['dave']}",
                         headers=headers_for(team['users']['dave']))
    assert resp.status_code == 200


@pytest.mark.parametrize('actor', ['alice', 'root'])
def test_owner_and_panel_admin_manage_every_role(client, team, actor):
    assert _set_role(client, team, actor, 'bob', 'owner').status_code == 200
    assert _role(team['members']['bob']) == 'owner'
    assert _set_role(client, team, actor, 'dave', 'viewer').status_code == 200
    # With a second owner in place, the first may be demoted.
    assert _set_role(client, team, actor, 'alice', 'admin').status_code == 200
    assert _role(team['members']['alice']) == 'admin'
