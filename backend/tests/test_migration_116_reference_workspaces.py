"""Links the panel made itself keep working after references are scoped."""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app import db


@pytest.fixture
def run(app, monkeypatch, tmp_path):
    path = Path(__file__).parents[1] / 'migrations/versions/116_reference_workspaces.py'
    spec = importlib.util.spec_from_file_location('m116', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'panel.db').as_posix())
    db.metadata.create_all(engine)

    def fill(**rows):
        with engine.begin() as conn:
            for table, values in rows.items():
                for value in values:
                    conn.execute(db.metadata.tables[table].insert().values(**value))

    def upgrade():
        with engine.begin() as conn:
            monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            migration.upgrade()

    def read(sql):
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(sa.text(sql))]

    fill(users=[{'id': 1, 'username': 'u', 'email': 'u@example.com'}],
         workspaces=[{'id': 1, 'name': 'Default', 'slug': 'default'},
                     {'id': 2, 'name': 'Two', 'slug': 'two'},
                     {'id': 3, 'name': 'Three', 'slug': 'three'}],
         projects=[{'id': 2, 'workspace_id': 2, 'name': 'P', 'slug': 'p'},
                   {'id': 3, 'workspace_id': 3, 'name': 'Q', 'slug': 'q'}])
    yield fill, upgrade, read
    engine.dispose()


def _app(id, name, **fields):
    return {'id': id, 'name': name, 'app_type': 'docker', 'user_id': 1,
            'created_at': datetime(2026, 1, id), **fields}


def _link(app_id, key, secret):
    return {'application_id': app_id, 'key': key, 'encrypted_value': '',
            'value_from': json.dumps({'kind': 'secret', 'secret': secret})}


def _secrets(read):
    return read('SELECT v.workspace_id, s.name, s.encrypted_value FROM secrets s '
                'JOIN secret_vaults v ON v.id = s.vault_id ORDER BY s.id')


def test_generated_secrets_follow_their_service(run):
    fill, upgrade, read = run
    fill(applications=[_app(1, 'api', project_id=2), _app(2, 'web', project_id=3),
                       _app(3, 'home', workspace_id=1)],
         secret_vaults=[{'id': 1, 'name': 'Manifest', 'slug': 'manifest'}],
         secrets=[{'vault_id': 1, 'name': 'api_key', 'encrypted_value': 'A'},
                  {'vault_id': 1, 'name': 'home_key', 'encrypted_value': 'H'}],
         environment_variables=[
             _link(1, 'KEY', 'api_key'),
             _link(3, 'KEY', 'home_key'),
             # Another service naming the secret is no proof that it is its own.
             _link(2, 'KEY', 'api_key')])
    upgrade()
    assert _secrets(read) == [(None, 'api_key', 'A'), (None, 'home_key', 'H'), (2, 'api_key', 'A')]


def test_a_secret_from_a_persons_vault_is_not_copied(run):
    fill, upgrade, read = run
    fill(applications=[_app(1, 'api', project_id=2)],
         secret_vaults=[{'id': 1, 'name': 'Mine', 'slug': 'mine', 'workspace_id': 3, 'created_by': 1},
                        {'id': 2, 'name': 'Manifest', 'slug': 'manifest'}],
         secrets=[{'vault_id': 1, 'name': 'api_key', 'encrypted_value': 'P'}],
         environment_variables=[_link(1, 'KEY', 'api_key')])
    upgrade()
    assert _secrets(read) == [(3, 'api_key', 'P')]


def test_installed_databases_follow_the_record(run):
    fill, upgrade, read = run
    apply_result = {'results': [
        {'type': 'provision_engine', 'service': 'cache', 'result': {'job_id': 'install'}},
        {'type': 'create_app', 'service': 'api', 'result': {'app_id': 1}}]}
    fill(applications=[_app(1, 'api', project_id=2), _app(2, 'cache'), _app(3, 'queue'),
                       _app(4, 'shop', workspace_id=3), _app(5, 'shop-db'),
                       _app(6, 'blog-db'), _app(7, 'blog', workspace_id=3)],
         deployment_jobs=[
             {'id': 'install', 'kind': 'template_install', 'status': 'succeeded',
              'result': json.dumps({'app_id': 2})},
             {'id': 'apply', 'kind': 'manifest.apply', 'status': 'succeeded',
              'result': json.dumps(apply_result)},
             {'id': 'scaffold', 'kind': 'framework.scaffold', 'status': 'succeeded', 'app_id': 4,
              'plan': json.dumps({'add_database': True})},
             # blog-db is older than blog, so this job did not install it.
             {'id': 'scaffold-2', 'kind': 'framework.scaffold', 'status': 'succeeded', 'app_id': 7,
              'plan': json.dumps({'add_database': True})}])
    upgrade()
    assert dict(read('SELECT name, workspace_id FROM applications')) == {
        'api': None, 'cache': 2, 'queue': None, 'shop': 3, 'shop-db': 3,
        'blog-db': None, 'blog': 3}
