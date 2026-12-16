"""Server references must accept the same UUID values as Server.id."""
import importlib.util
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app import db
from app.models.server import Server
from app.models.agent_plugin import AgentPluginInstall
from app.models.server_template import ServerTemplateAssignment


def test_backend_references_match_server_type():
    for model in (AgentPluginInstall, ServerTemplateAssignment):
        assert type(model.server_id.type) is type(Server.id.type)
        assert model.server_id.type.length == Server.id.type.length


def test_sqlite_upgrade_keeps_uuid_values_and_indexes(tmp_path, monkeypatch):
    path = Path(__file__).parents[1] / 'migrations/versions/114_server_reference_types.py'
    spec = importlib.util.spec_from_file_location('m114', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'server.db').as_posix())
    uuid = str(uuid4())
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE servers (id VARCHAR(36) PRIMARY KEY)')
        conn.exec_driver_sql('INSERT INTO servers VALUES (?)', (uuid,))
        for table in migration._TABLES:
            conn.exec_driver_sql(f'CREATE TABLE {table} (id INTEGER PRIMARY KEY, '
                                 'server_id INTEGER NOT NULL REFERENCES servers(id))')
            conn.exec_driver_sql(f'CREATE INDEX ix_{table} ON {table}(server_id)')
            conn.exec_driver_sql(f'INSERT INTO {table} VALUES (1, ?)', (uuid,))
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        migration.upgrade()
        for table in migration._TABLES:
            assert conn.exec_driver_sql(f'SELECT server_id FROM {table}').scalar() == uuid
            assert sa.inspect(conn).get_indexes(table)[0]['name'] == 'ix_' + table
            assert sa.inspect(conn).get_foreign_keys(table)[0]['referred_table'] == 'servers'
    engine.dispose()


def test_boot_persists_migration_head(app):
    # A model-created schema can serve queries even if the migration
    # transaction rolled back. Verify the database ledger independently.
    from app.services.migration_service import MigrationService

    head = MigrationService.get_status()['head_revision']
    assert head
    assert db.session.execute(sa.text('SELECT version_num FROM alembic_version')).scalar_one() == head


def test_boot_reports_failed_initial_migration(app, monkeypatch):
    from app.services.migration_service import MigrationService

    class IsolatedMigrationService(MigrationService):
        @classmethod
        def _fix_missing_columns(cls, db):
            raise RuntimeError('synthetic migration failure')

    monkeypatch.setitem(app.config, 'SQLALCHEMY_DATABASE_URI',
                        'postgresql://user:p%40ss@localhost/example')
    config = IsolatedMigrationService._get_alembic_config(app)
    assert config.get_main_option('sqlalchemy.url') == app.config['SQLALCHEMY_DATABASE_URI']
    IsolatedMigrationService.check_and_prepare(app)
    status = IsolatedMigrationService.get_status()
    assert status['current_revision'] is None
    assert status['needs_migration']


def test_existing_database_gets_native_column_types(app):
    from types import SimpleNamespace
    from app.services.migration_service import MigrationService

    # Emulate a previous release with an existing populated table, without
    # touching any real application's records or the shared model metadata.
    metadata = sa.MetaData()
    table = sa.Table('test_schema_114', metadata, sa.Column('id', sa.Integer, primary_key=True))
    table.create(db.engine)
    try:
        with db.engine.begin() as conn:
            conn.execute(table.insert().values(id=1))
        table.append_column(sa.Column('mode', sa.String(20)))
        table.append_column(sa.Column('created_at', sa.DateTime))
        table.append_column(sa.Column('revision', sa.Integer, server_default='2'))
        MigrationService._fix_missing_columns(SimpleNamespace(
            metadata=metadata, engine=db.engine, create_all=lambda: None))
        columns = {c['name']: c['type'] for c in sa.inspect(db.engine).get_columns(table.name)}
        if db.engine.dialect.name == 'postgresql':
            assert columns['mode'].length == 20
            assert isinstance(columns['created_at'], sa.DateTime)
        with db.engine.connect() as conn:
            assert conn.scalar(sa.select(table.c.revision)) == 2
    finally:
        table.drop(db.engine)


def test_uuid_server_lists_resolve_for_admin(client, auth_headers):
    server = Server(name='uuid-test', hostname='server.example.test')
    db.session.add(server)
    db.session.commit()
    for section in ('agent-plugins', 'server-templates'):
        assert client.get(f'/api/v1/{section}/server/{server.id}', headers=auth_headers).status_code == 200
