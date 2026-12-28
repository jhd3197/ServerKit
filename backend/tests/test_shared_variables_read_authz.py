"""GHSA-893r-j92f-5q9x: the resolved-variables routes took a resource id and
scope ids from the query string and checked neither, so any account could
read another workspace's variable groups.

Each refusal has its control: members still resolve their own.
"""
import pytest

from factories import headers_for, make_application, make_user


@pytest.fixture
def variables(app):
    from app import db
    from app.services.shared_resource_service import SharedResourceService
    from app.services.workspace_service import WorkspaceService
    admin = make_user(db, 'v893_admin', 'admin')
    member = make_user(db, 'v893_member', 'developer')
    outsider = make_user(db, 'v893_outsider', 'developer')
    ws_a = WorkspaceService.create_workspace({'name': 'V893-A'}, admin.id)
    WorkspaceService.add_member(ws_a.id, member.id)
    ws_b = WorkspaceService.create_workspace({'name': 'V893-B'}, outsider.id)
    group = SharedResourceService.create_group('workspace', ws_a.id, 'tenant-a')
    SharedResourceService.set_variable(group.id, 'TENANT_A_PLAIN', 'visible-value-a')
    SharedResourceService.set_variable(group.id, 'TENANT_A_KEY', 'secret-a', is_secret=True)
    app_a = make_application(db, name='v893-a', user_id=member.id, workspace_id=ws_a.id)
    SharedResourceService.attach_group(group.id, 'application', app_a.id)
    app_b = make_application(db, name='v893-b', user_id=outsider.id, workspace_id=ws_b.id)
    return {'member': member.id, 'outsider': outsider.id, 'admin': admin.id,
            'ws_a': ws_a.id, 'ws_b': ws_b.id, 'app_a': app_a.id, 'app_b': app_b.id}


def _resolved(client, user, path, **query):
    qs = '&'.join(f'{key}={value}' for key, value in query.items())
    return client.get(f'/api/v1/shared/{path}?{qs}', headers=headers_for(user))


_NEEDLES = ('TENANT_A_PLAIN', 'TENANT_A_KEY', 'visible-value-a', 'secret-a', 'tenant-a')


def test_outsider_cannot_layer_in_a_foreign_workspace(client, variables):
    """The reported call: the caller's OWN app, another workspace's id."""
    resp = _resolved(client, variables['outsider'], 'resolved/hierarchical',
                     resource_type='application', resource_id=variables['app_b'],
                     workspace_id=variables['ws_a'])
    assert resp.status_code in (403, 404)
    assert not [n for n in _NEEDLES if n in resp.get_data(as_text=True)]


@pytest.mark.parametrize('path', ['resolved', 'resolved/hierarchical'])
def test_outsider_cannot_resolve_a_foreign_resource(client, variables, path):
    resp = _resolved(client, variables['outsider'], path,
                     resource_type='application', resource_id=variables['app_a'])
    assert resp.status_code in (403, 404)
    assert not [n for n in _NEEDLES if n in resp.get_data(as_text=True)]


@pytest.mark.parametrize('path', ['resolved', 'resolved/hierarchical'])
def test_unknown_resource_types_fail_closed(client, variables, path):
    resp = _resolved(client, variables['outsider'], path,
                     resource_type='nonsense', resource_id=1, workspace_id=variables['ws_b'])
    assert resp.status_code == 403


@pytest.mark.parametrize('who', ['member', 'admin'])
def test_members_still_resolve_their_own(client, variables, who):
    resp = _resolved(client, variables[who], 'resolved/hierarchical',
                     resource_type='application', resource_id=variables['app_a'],
                     workspace_id=variables['ws_a'])
    assert resp.status_code == 200
    keys = {row['key'] for row in resp.get_json()['variables']}
    assert {'TENANT_A_PLAIN', 'TENANT_A_KEY'} <= keys
    assert 'secret-a' not in resp.get_data(as_text=True)      # still masked
    flat = _resolved(client, variables[who], 'resolved',
                     resource_type='application', resource_id=variables['app_a'])
    assert flat.status_code == 200
    assert 'TENANT_A_PLAIN' in flat.get_data(as_text=True)


def test_outsider_still_resolves_inside_their_own_workspace(client, variables):
    resp = _resolved(client, variables['outsider'], 'resolved/hierarchical',
                     resource_type='application', resource_id=variables['app_b'],
                     workspace_id=variables['ws_b'])
    assert resp.status_code == 200


# ------------------------------------------------- interpolation and masking
#
# The other half of the same report: `{{group.KEY}}` references are resolved on
# plaintext, and the result used to be masked only by the referring variable's
# own flag. A plain variable holding `{{group.SOME_SECRET}}` read it back.

def test_tags_are_read_like_the_resource_they_describe(client, variables):
    """`/shared/tags` listed any resource's tags, and every resource carrying a
    tag, to any account."""
    from app.services.shared_resource_service import SharedResourceService
    for app_id in (variables['app_a'], variables['app_b']):
        SharedResourceService.add_tag('application', app_id, 'v893-prod')
    on_a = {'resource_type': 'application', 'resource_id': variables['app_a']}
    assert _resolved(client, variables['outsider'], 'tags', **on_a).status_code == 403
    assert _resolved(client, variables['member'], 'tags', **on_a).status_code == 200

    def tagged(who):
        rows = _resolved(client, variables[who], 'tags', tag='v893-prod').get_json()['resources']
        return sorted(int(row['resource_id']) for row in rows)
    assert tagged('outsider') == [variables['app_b']]
    assert tagged('member') == [variables['app_a']]
    assert tagged('admin') == sorted([variables['app_a'], variables['app_b']])


@pytest.fixture
def references(app):
    from app import db
    from app.services.shared_resource_service import SharedResourceService
    from app.services.workspace_service import WorkspaceService
    admin = make_user(db, 'v893i_admin', 'admin')
    member = make_user(db, 'v893i_member', 'developer')
    # Reads the victim workspace, writes only in their own.
    reader = make_user(db, 'v893i_reader', 'developer')
    victim = WorkspaceService.create_workspace({'name': 'V893I-Victim'}, admin.id)
    WorkspaceService.add_member(victim.id, member.id)
    WorkspaceService.add_member(victim.id, reader.id, role='viewer')
    own = WorkspaceService.create_workspace({'name': 'V893I-Own'}, reader.id)

    secrets = SharedResourceService.create_group('workspace', victim.id, 'victim-secrets')
    SharedResourceService.set_variable(secrets.id, 'DB_PASSWORD', 'VICTIM-TOPSECRET-123',
                                       is_secret=True)
    SharedResourceService.set_variable(secrets.id, 'DB_HOST', 'db.internal')
    SharedResourceService.set_variable(secrets.id, 'DB_URL', 'postgres://{{group.DB_HOST}}/app')
    # Written by an ordinary member of the victim workspace.
    SharedResourceService.set_variable(secrets.id, 'LEAK', '{{group.DB_PASSWORD}}')
    SharedResourceService.set_variable(secrets.id, 'LEAK_CHAIN', 'x-{{group.LEAK}}-x')
    member_app = make_application(db, name='v893i-m', user_id=member.id,
                                  workspace_id=victim.id)

    # The reported carrier: a group and app the attacker owns elsewhere.
    carrier = SharedResourceService.create_group('workspace', own.id, 'leak-group')
    SharedResourceService.set_variable(carrier.id, 'CARRIED', '{{group.DB_PASSWORD}}')
    reader_app = make_application(db, name='v893i-r', user_id=reader.id, workspace_id=own.id)
    SharedResourceService.attach_group(carrier.id, 'application', reader_app.id)
    return {'member': member.id, 'reader': reader.id, 'victim': victim.id,
            'member_app': member_app.id, 'reader_app': reader_app.id}


def _values(resp):
    assert resp.status_code == 200
    return {row['key']: row['value'] for row in resp.get_json()['variables']}


def test_a_reference_to_a_secret_is_masked_like_the_secret(client, references):
    resp = _resolved(client, references['member'], 'resolved/hierarchical',
                     resource_type='application', resource_id=references['member_app'],
                     workspace_id=references['victim'])
    values = _values(resp)
    assert 'VICTIM-TOPSECRET-123' not in resp.get_data(as_text=True)
    assert values['LEAK'] == values['LEAK_CHAIN'] == values['DB_PASSWORD']
    # Control: a reference to a plain value still resolves in the clear.
    assert values['DB_URL'] == 'postgres://db.internal/app'


def test_a_carrier_group_cannot_read_a_readable_workspaces_secret(client, references):
    """The reported call, by someone the scope check lets through: their own
    app and group, layered over a workspace they may only read."""
    resp = _resolved(client, references['reader'], 'resolved/hierarchical',
                     resource_type='application', resource_id=references['reader_app'],
                     workspace_id=references['victim'])
    values = _values(resp)
    assert 'VICTIM-TOPSECRET-123' not in resp.get_data(as_text=True)
    assert values['CARRIED'] == values['DB_PASSWORD']


def test_unmasked_resolution_still_interpolates_secrets(app, references):
    """The deploy path asks for plaintext and must keep getting it."""
    from app.services.shared_resource_service import SharedResourceService
    rows = SharedResourceService.resolve_hierarchical(
        'application', references['member_app'],
        context={'workspace_id': references['victim']}, mask_secrets=False)
    values = {row['key']: row['value'] for row in rows}
    assert values['LEAK'] == 'VICTIM-TOPSECRET-123'
    assert values['LEAK_CHAIN'] == 'x-VICTIM-TOPSECRET-123-x'
