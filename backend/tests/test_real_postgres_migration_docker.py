"""Exercise the panel's PostgreSQL 16 migration and in-place dump recovery.

SERVERKIT_DOCKER_BUILDS=1 pytest tests/test_real_postgres_migration_docker.py

Replays the checkout's migrations through the previous stable schema revision.
This is a database rehearsal, independent of installer and release artifacts.
"""
import os
import subprocess
import time
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory
from flask import Flask
from flask_migrate import Migrate

from app import db
from app.jobs import registry
from app.jobs.consumer import JobConsumer
from app.jobs.models import Job
from app.jobs.service import JobService
from app.models import AgentPlugin, Server, ServerGroup, ServerTemplate
from app.services.migration_service import MigrationService


pytestmark = [
    pytest.mark.docker_builds,
    pytest.mark.skipif(os.environ.get('SERVERKIT_DOCKER_BUILDS') != '1',
                       reason='Opt in with SERVERKIT_DOCKER_BUILDS=1'),
]
PREVIOUS = '113_wordpress_multisite_mode'
REFERENCES = (
    ('agent_plugin_installs', 'plugin_id'),
    ('server_template_assignments', 'template_id'),
)


def _docker(*args, check=True):
    result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=180)
    if check and result.returncode:
        pytest.fail(result.stderr)
    return result


@pytest.fixture
def postgres():
    password = uuid4().hex
    container = _docker(
        'run', '--rm', '-d', '--tmpfs', '/var/lib/postgresql/data:rw,size=512m',
        '-p', '127.0.0.1::5432', '-e', 'POSTGRES_DB=panel',
        '-e', f'POSTGRES_PASSWORD={password}', 'postgres:16-alpine',
    ).stdout.strip()
    try:
        endpoint = _docker('port', container, '5432/tcp').stdout.strip()
        assert endpoint.startswith('127.0.0.1:')
        deadline = time.monotonic() + 60
        while _docker('exec', container, 'pg_isready', '-h', '127.0.0.1',
                      '-U', 'postgres', '-d', 'panel', check=False).returncode:
            assert time.monotonic() < deadline, 'PostgreSQL did not start'
            time.sleep(1)

        # Never consult the host's database configuration or launch background jobs.
        app = Flask(__name__)
        app.config['SQLALCHEMY_DATABASE_URI'] = (
            f'postgresql+psycopg://postgres:{password}@{endpoint}/panel')
        db.init_app(app)
        Migrate(app, db)
        with app.app_context():
            try:
                yield container, MigrationService._get_alembic_config(app)
            finally:
                db.session.remove()
                db.engine.dispose()
    finally:
        _docker('stop', '-t', '5', container)


def _seed(conn, server_id, parent, child):
    conn.execute(ServerGroup.__table__.insert(), {'id': parent, 'name': 'Parent'})
    conn.execute(ServerGroup.__table__.insert(),
                 {'id': child, 'name': 'Child', 'parent_id': parent})
    conn.execute(Server.__table__.insert(),
                 {'id': str(server_id), 'name': 'Bound server', 'group_id': child})
    conn.execute(AgentPlugin.__table__.insert(),
                 {'id': 1, 'name': 'plugin', 'display_name': 'Plugin', 'version': '1'})
    conn.execute(ServerTemplate.__table__.insert(), {'id': 1, 'name': 'template'})
    for table, binding in REFERENCES:
        if isinstance(server_id, int):
            # PostgreSQL cannot enforce an integer FK to servers.id (varchar).
            # Model the legacy integer case separately from valid UUID FKs.
            fk, = [fk for fk in sa.inspect(conn).get_foreign_keys(table)
                   if fk['constrained_columns'] == ['server_id']]
            conn.exec_driver_sql(f'ALTER TABLE {table} DROP CONSTRAINT "{fk["name"]}"')
            conn.exec_driver_sql(f'ALTER TABLE {table} ALTER COLUMN server_id '
                                 'TYPE integer USING server_id::integer')
        conn.execute(sa.text(f'INSERT INTO {table} ({binding}, server_id) VALUES (1, :id)'),
                     {'id': server_id})


def _check(revision, server_id, parent, child, uuid_fk):
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT version_num FROM alembic_version').scalar_one() == revision
        assert conn.exec_driver_sql('SELECT id FROM servers').scalar_one() == str(server_id)
        assert conn.exec_driver_sql('SELECT kind, status, owner_id FROM jobs').all() == [
            ('migration.fixture', 'pending', str(server_id))]
        assert conn.exec_driver_sql(
            'SELECT s.id, c.id, p.id FROM servers s JOIN server_groups c ON s.group_id = c.id '
            'JOIN server_groups p ON c.parent_id = p.id'
        ).all() == [(str(server_id), child, parent)]
        inspector = sa.inspect(conn)
        for table, binding in REFERENCES:
            column = next(c for c in inspector.get_columns(table) if c['name'] == 'server_id')
            assert not column['nullable']
            if isinstance(server_id, int):
                assert isinstance(column['type'], sa.Integer)
            else:
                assert isinstance(column['type'], sa.String) and column['type'].length == 36
            assert any(idx['column_names'] == ['server_id'] for idx in inspector.get_indexes(table))
            if uuid_fk:
                assert any(fk['referred_table'] == 'servers'
                           and fk['constrained_columns'] == ['server_id']
                           for fk in inspector.get_foreign_keys(table))
            assert conn.exec_driver_sql(f'SELECT {binding}, server_id FROM {table}').all() == [
                (1, server_id)]


@pytest.mark.parametrize('legacy', [False, True], ids=['uuid-fks', 'legacy-integers'])
def test_previous_upgrade_restore_and_retry(postgres, legacy, monkeypatch):
    container, cfg = postgres
    head = ScriptDirectory.from_config(cfg).get_current_head()
    assert head and head != PREVIOUS
    parent, child = str(uuid4()), str(uuid4())
    server_id = 42 if legacy else str(uuid4())

    # Match the model preparation that precedes Alembic at panel boot.
    MigrationService._fix_missing_columns(db)
    command.upgrade(cfg, PREVIOUS)
    with db.engine.begin() as conn:
        assert conn.dialect.server_version_info[0] == 16
        _seed(conn, server_id, parent, child)
    monkeypatch.setitem(registry._HANDLERS, 'migration.fixture', lambda job: {'server': job.owner_id})
    job_id = JobService.enqueue('migration.fixture', owner_type='server', owner_id=server_id).id
    db.session.remove()
    _check(PREVIOUS, server_id, parent, child, not legacy)
    dump = '/tmp/before.dump'
    _docker('exec', container, 'pg_dump', '-U', 'postgres', '-Fc', '-f', dump, 'panel')
    assert 'server_groups' in _docker('exec', container, 'pg_restore', '-l', dump).stdout

    command.upgrade(cfg, 'head')
    _check(head, str(server_id), parent, child, not legacy)
    _consume(job_id, server_id)
    with db.engine.begin() as conn:
        # A new UUID must work after the conversion and disappear after recovery.
        new_id = str(uuid4())
        conn.execute(Server.__table__.insert(), {'id': new_id, 'name': 'Post-upgrade'})
        for table, binding in REFERENCES:
            conn.execute(sa.text(f'INSERT INTO {table} ({binding}, server_id) VALUES (1, :id)'),
                         {'id': new_id})

    db.engine.dispose()
    _docker('exec', container, 'pg_restore', '--clean', '--if-exists', '--exit-on-error',
            '-U', 'postgres', '-d', 'panel', dump)
    _check(PREVIOUS, server_id, parent, child, not legacy)
    command.upgrade(cfg, 'head')
    _check(head, str(server_id), parent, child, not legacy)
    _consume(job_id, server_id)


def _consume(job_id, server_id):
    # No worker thread. Drain a single real Queue Bus message synchronously.
    assert JobConsumer().process_batch() == 1
    db.session.remove()
    job = db.session.get(Job, job_id)
    assert job.status == Job.STATUS_SUCCEEDED
    assert job.get_result() == {'server': str(server_id)}
    db.session.remove()
