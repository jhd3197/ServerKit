"""The database explorer against a PostgreSQL container.

The Docker table and query routes used to assume MySQL: they exec'd `mysql`
into a postgres image, which has no such binary, so the explorer showed

    Couldn't connect: command failed (exit 127)

for every app database running on Postgres. Discovery also read a Postgres
service's credentials only from the list form of `environment:`, so the map
form (`POSTGRES_USER: app`) fell back to the `postgres` role and no database.

These tests script subprocess through the shared `fake_subprocess` fixture,
so nothing here needs Docker.
"""
import pytest

from app.services.database_service import DatabaseService


PSQL_PROBE = ['docker', 'exec', 'app-db-1', 'psql', '--version']


def test_postgres_container_is_detected(fake_subprocess):
    fake_subprocess.script(PSQL_PROBE, stdout='psql (PostgreSQL) 18.1')
    assert DatabaseService.docker_is_postgres('app-db-1') is True


def test_mysql_container_is_not_postgres(fake_subprocess):
    fake_subprocess.script(['docker', 'exec', 'mysql-8', 'psql'], returncode=127,
                           stderr='exec: "psql": executable file not found in $PATH')
    assert DatabaseService.docker_is_postgres('mysql-8') is False


def test_legacy_probe_handles_reused_names(fake_subprocess):
    fake_subprocess.script(PSQL_PROBE, returncode=1, stderr='container is not running')
    assert DatabaseService.docker_is_postgres('app-db-1') is False

    fake_subprocess.script(PSQL_PROBE, stdout='psql (PostgreSQL) 18.1')
    assert DatabaseService.docker_is_postgres('app-db-1') is True
    fake_subprocess.script(PSQL_PROBE, returncode=127)
    assert DatabaseService.docker_is_postgres('app-db-1') is False


def test_tables_are_listed_with_psql_as_the_app_user(fake_subprocess):
    fake_subprocess.script(['docker', 'exec'], stdout='relname,reltuples\nbookings,12\nsites,-1\n')

    result = DatabaseService.docker_pg_get_tables('app-db-1', 'app', user='app')

    assert result == {
        'connected': True,
        'error': None,
        'tables': [{'name': 'bookings', 'rows': 12}, {'name': 'sites', 'rows': None}],
    }
    cmd = fake_subprocess.argv_for(['docker', 'exec'])
    assert cmd[cmd.index('psql') - 1] == 'app-db-1'
    assert 'pg_catalog.pg_class' in cmd[cmd.index('-c') + 1]
    assert '--csv' in cmd
    assert cmd[cmd.index('-U') + 1] == 'app'
    assert cmd[cmd.index('-d') + 1] == 'app'
    assert 'mysql' not in cmd and 'mariadb' not in cmd


def test_tables_report_a_failed_connection(fake_subprocess):
    fake_subprocess.script(['docker', 'exec'], returncode=2,
                           stderr='psql: error: FATAL:  role "postgres" does not exist')

    result = DatabaseService.docker_pg_get_tables('app-db-1', 'app')

    assert result['connected'] is False
    assert 'role "postgres" does not exist' in result['error']


def test_query_returns_columns_and_rows(fake_subprocess):
    fake_subprocess.script(['docker', 'exec'], stdout='id,name\n1,"Lake,\tRoad\nEast"\n2,\n')

    result = DatabaseService.docker_pg_execute_query('app-db-1', 'app', 'SELECT id, name FROM sites', user='app')

    assert result['success'] is True
    assert result['columns'] == ['id', 'name']
    assert result['rows'] == [['1', 'Lake,\tRoad\nEast'], ['2', None]]


def test_host_console_truncates_records_and_preserves_nulls(fake_subprocess):
    fake_subprocess.script(['sudo'], stdout='name\n\n"two\nlines"\nlast\n')
    result = DatabaseService.pg_execute_query('app', 'SELECT name FROM sites', max_rows=2)
    assert result['rows'] == [[None], ['two\nlines']]
    assert result['truncated'] and result['total_rows'] == 3


def test_readonly_query_runs_in_a_read_only_session(fake_subprocess):
    """`SELECT 1; DELETE ...` passes the first-word check; the server must
    still refuse the write."""
    fake_subprocess.script(['docker', 'exec'], stdout='?column?\n1\n')

    DatabaseService.docker_pg_execute_query('app-db-1', 'app', 'SELECT 1', password='pw')

    cmd = fake_subprocess.argv_for(['docker', 'exec'])
    env = fake_subprocess.kwargs_for(['docker', 'exec'])['env']
    assert cmd[cmd.index('PGOPTIONS') - 1] == '-e'
    assert env['PGOPTIONS'] == '-c default_transaction_read_only=on'
    assert env['PGPASSWORD'] == 'pw'
    assert 'pw' not in cmd


def test_write_query_is_refused_in_readonly_mode(fake_subprocess):
    result = DatabaseService.docker_pg_execute_query('app-db-1', 'app', 'DELETE FROM sites')

    assert result['success'] is False
    assert fake_subprocess.calls == []


def test_writable_query_has_no_read_only_session(fake_subprocess):
    fake_subprocess.script(['docker', 'exec'], stdout='')

    DatabaseService.docker_pg_execute_query('app-db-1', 'app', 'DELETE FROM sites', readonly=False)

    assert 'PGOPTIONS' not in fake_subprocess.argv_for(['docker', 'exec'])


@pytest.mark.parametrize('environment', [
    {'POSTGRES_USER': 'app', 'POSTGRES_PASSWORD': '${PG_PASS:?set PG_PASS in .env}', 'POSTGRES_DB': 'app_db'},
    ['POSTGRES_USER=app', 'POSTGRES_PASSWORD=${PG_PASS}', 'POSTGRES_DB=app_db'],
])
def test_compose_env_reads_both_forms(environment):
    assert DatabaseService._compose_env(environment, {'PG_PASS': 's3cret'}) == {
        'POSTGRES_USER': 'app', 'POSTGRES_PASSWORD': 's3cret', 'POSTGRES_DB': 'app_db',
    }


def test_compose_env_resolves_defaults_and_drops_unset_variables():
    env = DatabaseService._compose_env(
        {'A': '${MISSING:-fallback}', 'B': '${MISSING:?required}', 'C': '${MISSING}', 'D': 5}, {})
    assert env == {'A': 'fallback', 'B': None, 'C': None, 'D': '5'}


def test_compose_pass_through_and_empty_values():
    env = DatabaseService._compose_env(
        ['A', 'B=${EMPTY-default}', 'C=${EMPTY:-default}'], {'A': 'value', 'EMPTY': ''})
    assert env == {'A': 'value', 'B': '', 'C': 'default'}


def test_discovery_reads_a_map_form_postgres_service(tmp_path, monkeypatch):
    (tmp_path / 'docker-compose.yml').write_text(
        'services:\n'
        '  db:\n'
        '    image: postgres:18\n'
        '    environment:\n'
        '      POSTGRES_USER: app\n'
        '      POSTGRES_PASSWORD: ${PG_PASS:?set PG_PASS in .env}\n'
        '      POSTGRES_DB: app_db\n'
    )
    (tmp_path / '.env').write_text('PG_PASS=s3cret\n')
    monkeypatch.setattr(DatabaseService, '_resolve_app_container',
                        staticmethod(lambda *a, **k: 'app-db-1'))

    [db] = DatabaseService.get_app_database_info('app', str(tmp_path))

    assert (db['type'], db['user'], db['database'], db['password']) == \
        ('postgresql', 'app', 'app_db', 's3cret')


def test_discovery_names_the_database_after_the_user_when_unset(tmp_path, monkeypatch):
    (tmp_path / 'docker-compose.yml').write_text(
        'services:\n  db:\n    image: postgres:18\n    environment:\n      POSTGRES_USER: app\n')
    monkeypatch.setattr(DatabaseService, '_resolve_app_container',
                        staticmethod(lambda *a, **k: 'app-db-1'))

    [db] = DatabaseService.get_app_database_info('app', str(tmp_path))

    assert db['database'] == 'app'


def test_discovery_uses_compose_precedence_and_the_database_overlay(app, tmp_path, monkeypatch):
    from test_compose_env_overlay import _make_compose_app, _set_local

    monkeypatch.setattr(DatabaseService, '_resolve_app_container', lambda *a, **k: 'app-db-1')
    with app.app_context():
        project = _make_compose_app(tmp_path)
        (tmp_path / 'docker-compose.yml').write_text(
            'services:\n  db:\n    image: postgres:16\n    environment:\n'
            '      POSTGRES_USER: ${DB_USER}\n'
            '      POSTGRES_DB: ${DB_NAME:-demo}\n'
            '      POSTGRES_PASSWORD: ${DB_PASS:?required}\n', encoding='utf-8')
        (tmp_path / '.env').write_text("DB_USER='file-user'\nDB_NAME='file-name'\n", encoding='utf-8')
        _set_local(project.id, 'DB_USER', 'panel-user')
        _set_local(project.id, 'DB_NAME', 'other-name', target_service='web')
        _set_local(project.id, 'DB_PASS', 'panel-password', is_secret=True)
        _set_local(project.id, 'POSTGRES_USER', 'db-user', target_service='db')
        [db] = DatabaseService.get_app_database_info(project.name, project.root_path)
    assert (db['user'], db['database'], db['password']) == ('db-user', 'file-name', 'panel-password')
