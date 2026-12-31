"""References in a repository file stay inside the service's own workspace."""
import pytest
import yaml

import app.models.application_manifest  # noqa: F401
from app.services.env_reference_service import EnvReferenceResolver
from app.services.env_service import EnvService
from app.services.managed_database_service import ManagedDatabaseService
from app.services.manifest_apply_service import ManifestApplyService
from factories import make_application, make_user


def _workspace(name):
    from app import db
    from app.models import Environment, Project
    from app.models.workspace import Workspace
    ws = Workspace(name=name, slug=name)
    db.session.add(ws)
    db.session.flush()
    project = Project(workspace_id=ws.id, name=name, slug=name)
    db.session.add(project)
    db.session.flush()
    db.session.add(Environment(project_id=project.id, name='Prod', slug='prod', is_default=True))
    db.session.commit()
    return ws, project


def _app(name, owner, **fields):
    from app import db
    return make_application(db, name=name, status='running', port=8000,
                            user_id=owner.id, **fields)


def _secret(slug, name, value, workspace_id):
    from app import db
    from app.models.secret_vault import Secret, SecretVault
    from app.utils.crypto import encrypt_secret
    vault = SecretVault.query.filter_by(slug=slug).first()
    if vault is None:
        vault = SecretVault(name=slug, slug=slug, workspace_id=workspace_id)
        db.session.add(vault)
        db.session.flush()
    db.session.add(Secret(vault_id=vault.id, name=name, encrypted_value=encrypt_secret(value)))
    db.session.commit()


@pytest.fixture
def spaces(app, monkeypatch):
    from app import db
    from app.plugins_sdk import notify
    monkeypatch.setattr(notify, 'send', lambda *a, **k: None)
    owner = make_user(db, role='admin')
    return owner, _workspace('mine'), _workspace('other')


def _push(tmp_path, app_row, services):
    from app import db
    from app.services.manifest_sync_service import ManifestSyncService
    app_row.root_path = str(tmp_path)
    db.session.commit()
    (tmp_path / 'serverkit.yaml').write_text(
        yaml.safe_dump({'version': 1, 'services': services}), encoding='utf-8')
    return ManifestSyncService.resync_for_app(app_row.id, commit='c1')


def _web(env_vars):
    return {'name': 'api', 'type': 'web', 'port': 8000, 'autoDeploy': True, 'envVars': env_vars}


def _value(app_row, key='LINK'):
    return EnvService.get_effective_env(app_row.id).get(key)


def test_push_cannot_read_a_database_of_another_workspace(spaces, tmp_path):
    owner, (_, project), (other, _) = spaces
    row = ManagedDatabaseService.record_provisioned(
        'mysql', 'shop', admin_username='root', admin_secret='not-yours', workspace_id=other.id)
    api = _app('api', owner, project_id=project.id)
    link = {'key': 'LINK', 'fromService': {'name': 'shop', 'property': 'password'}}
    _push(tmp_path, api, [_web([link]), {'name': 'shop', 'type': 'mysql'}])
    assert not _value(api)
    # Declaring the name must not take the record over either.
    assert row.workspace_id == other.id


@pytest.mark.parametrize('ref', ['stripe', 'other-vault/stripe'])
def test_push_cannot_read_a_secret_of_another_workspace(spaces, tmp_path, ref):
    owner, (_, project), (other, _) = spaces
    _secret('other-vault', 'stripe', 'not-yours', other.id)
    api = _app('api', owner, project_id=project.id)
    _push(tmp_path, api, [_web([{'key': 'LINK', 'fromSecret': ref}])])
    assert not _value(api)


def test_own_secret_wins_over_an_older_one_elsewhere(spaces, tmp_path):
    owner, (mine, project), (other, _) = spaces
    _secret('other-vault', 'stripe', 'not-yours', other.id)
    _secret('my-vault', 'stripe', 'mine', mine.id)
    api = _app('api', owner, project_id=project.id)
    _push(tmp_path, api, [_web([{'key': 'LINK', 'fromSecret': 'stripe'}])])
    assert _value(api) == 'mine'


def test_own_database_wins_over_an_older_one_elsewhere(spaces, tmp_path):
    owner, (mine, project), (other, _) = spaces
    ManagedDatabaseService.adopt('mysql', 'db.other', 'shop', admin_username='u',
                                 admin_secret='not-yours', workspace_id=other.id)
    ManagedDatabaseService.adopt('mysql', 'db.mine', 'shop', admin_username='u',
                                 admin_secret='mine', workspace_id=mine.id)
    api = _app('api', owner, project_id=project.id)
    link = {'key': 'LINK', 'fromService': {'name': 'shop', 'property': 'password'}}
    _push(tmp_path, api, [_web([link]), {'name': 'shop', 'type': 'mysql'}])
    assert _value(api) == 'mine'


def test_a_database_without_a_workspace_follows_its_service(spaces):
    owner, (_, project), (_, other_project) = spaces
    api = _app('api', owner, project_id=project.id)
    theirs = _app('blog', owner, project_id=other_project.id)
    ManagedDatabaseService.record_provisioned(
        'mysql', 'blogdb', admin_username='u', admin_secret='not-yours',
        owner_application_id=theirs.id)
    ref = {'kind': 'service', 'service': 'blogdb', 'property': 'password'}
    assert EnvReferenceResolver.resolve(api, ref)[0] is None
    assert EnvReferenceResolver.resolve(theirs, ref)[0] == 'not-yours'


def test_rows_without_a_workspace_belong_to_default(spaces):
    from app.models import Project
    from app import db
    from app.services.workspace_service import WorkspaceService
    owner, (_, project), _ = spaces
    default = Project(workspace_id=WorkspaceService.ensure_default_workspace().id,
                      name='Default', slug='default-project')
    db.session.add(default)
    db.session.commit()
    _secret('loose', 'token', 'value', None)
    ref = {'kind': 'secret', 'secret': 'token'}
    assert EnvReferenceResolver.resolve(_app('a', owner, project_id=default.id), ref)[0] == 'value'
    assert EnvReferenceResolver.resolve(_app('b', owner, project_id=project.id), ref)[0] is None


def test_services_are_found_in_the_workspace_only(spaces):
    owner, (mine, project), (other, other_project) = spaces
    api = _app('api', owner, project_id=project.id)
    _app('cache', owner, project_id=other_project.id)
    _app('queue', owner, workspace_id=other.id)
    near = _app('search', owner, workspace_id=mine.id)
    find = EnvReferenceResolver.find_sibling_app
    assert find(api, 'cache') is None
    assert find(api, 'queue') is None
    assert find(api, 'search').id == near.id


def test_a_service_moved_away_loses_its_old_project(spaces):
    owner, (mine, project), (other, _) = spaces
    api = _app('api', owner, project_id=project.id, workspace_id=mine.id)
    cache = _app('cache', owner, project_id=project.id, workspace_id=mine.id)
    assert EnvReferenceResolver.find_sibling_app(api, 'cache').id == cache.id
    api.workspace_id = other.id
    assert EnvReferenceResolver.find_sibling_app(api, 'cache') is None


def test_an_attached_service_works_across_workspaces(spaces):
    from app import db
    from app.models.app_attachment import AppAttachment
    owner, (_, project), (other, _) = spaces
    api = _app('api', owner, project_id=project.id)
    store = _app('store', owner, workspace_id=other.id)
    _secret('serverkit-attachments', 'app-key', 'mine', None)
    _secret('serverkit-attachments', 'someone-elses-key', 'not-yours', None)
    row = AppAttachment(app_id=api.id, service_app_id=store.id, kind='storage')
    row.details = {'secret_name': 'app-key'}
    db.session.add(row)
    db.session.commit()

    def secret(name):
        return EnvReferenceResolver.resolve(api, {'kind': 'secret', 'secret': name})[0]
    assert EnvReferenceResolver.find_sibling_app(api, 'store').id == store.id
    assert secret('serverkit-attachments/app-key') == 'mine'
    assert secret('serverkit-attachments/someone-elses-key') is None


@pytest.mark.parametrize('slug', ['serverkit-attachments', 'serverkit-observability', 'recipe-runs'])
def test_panel_vaults_are_not_open_to_the_default_workspace(spaces, slug):
    from app.services.workspace_service import WorkspaceService
    owner, _, _ = spaces
    api = _app('api', owner, workspace_id=WorkspaceService.ensure_default_workspace().id)
    _secret(slug, 'token', 'not-yours', None)
    for name in ('token', f'{slug}/token'):
        assert EnvReferenceResolver.resolve(api, {'kind': 'secret', 'secret': name})[0] is None


def test_each_workspace_generates_its_own_secret(spaces, tmp_path):
    from app.models.secret_vault import SecretVault
    owner, (mine, project), (other, other_project) = spaces
    values = []
    for number, target in enumerate((project, other_project)):
        api = _app('api', owner, project_id=target.id)
        folder = tmp_path / str(number)
        folder.mkdir()
        services = [_web([{'key': 'LINK', 'generate': True}])]
        _push(folder, api, services)
        values.append(_value(api))
        _push(folder, api, services)
        assert _value(api) == values[-1]
    assert all(values) and values[0] != values[1]
    assert {v.workspace_id for v in SecretVault.query.filter(SecretVault.slug.like('manifest%'))} \
        == {mine.id, other.id}


def test_backup_policy_stays_on_the_own_database(spaces):
    owner, (_, project), (other, _) = spaces
    ManagedDatabaseService.record_provisioned('mysql', 'shop', workspace_id=other.id)
    with pytest.raises(RuntimeError):
        ManifestApplyService._do_upsert_backup_policy(project, None, {
            'target': 'database', 'engine': 'mysql', 'db_name': 'shop',
            'schedule': '0 3 * * *', 'retain': 3, 'offsite': False}, owner.id)


def test_installed_engine_joins_the_workspace(spaces, monkeypatch):
    from app.services import database_engine_service
    from app.services.deployment_job_service import DeploymentJobService
    owner, (mine, project), (other, _) = spaces
    _app('cache', owner, workspace_id=other.id)
    steps = ManifestApplyService._plan_db(project, {'db_engine': 'redis', 'name': 'cache'})
    assert [step['type'] for step in steps] == ['provision_engine']
    seen = {}
    monkeypatch.setattr(database_engine_service, 'plan_install',
                        lambda **k: {'app_name': 'cache', 'variables': {}})
    monkeypatch.setattr(DeploymentJobService, 'install_template', classmethod(
        lambda cls, **k: seen.update(k) or {'success': True, 'job_id': 'j'}))
    ManifestApplyService._do_provision_engine(project, None, steps[0]['payload'], owner.id)
    assert seen['workspace_id'] == mine.id
