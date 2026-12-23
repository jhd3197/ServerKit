"""The database explorer against a PostgreSQL container.

The Docker table and query routes used to assume MySQL: they exec'd `mysql`
into a postgres image, which has no such binary, so the explorer showed

    Couldn't connect: command failed (exit 127)

for every app database running on Postgres. Discovery also read a Postgres
service's credentials only from the list form of `environment:`, so the map
form (`POSTGRES_USER: app`) fell back to the `postgres` role and no database.

These tests stub `subprocess.run` so nothing here needs Docker.
"""
import pytest

from app.services import database_service as ds
from app.services.database_service import DatabaseService


@pytest.fixture(autouse=True)
def clear_pg_cache():
    DatabaseService._docker_pg_cache.clear()
    yield
    DatabaseService._docker_pg_cache.clear()


class _Result:
    def __init__(self, returncode=0, stdout='', stderr=''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _fake_run(has_psql=True, stdout=''):
    calls = []

    def run(cmd, *args, **kwargs):
        calls.append((cmd, kwargs.get('env') or {}))
        if cmd[-1] == '--version':
            if has_psql and cmd[3] == 'psql':
                return _Result(0, 'psql (PostgreSQL) 18.1')
            return _Result(127, stderr=f'exec: "{cmd[3]}": executable file not found in $PATH')
        return _Result(0, stdout)

    run.calls = calls
    return run


def test_postgres_container_is_detected(monkeypatch):
    monkeypatch.setattr(ds.subprocess, 'run', _fake_run(has_psql=True))
    assert DatabaseService.docker_is_postgres('app-db-1') is True


def test_mysql_container_is_not_postgres(monkeypatch):
    monkeypatch.setattr(ds.subprocess, 'run', _fake_run(has_psql=False))
    assert DatabaseService.docker_is_postgres('mysql-8') is False


def test_only_a_positive_probe_is_cached(monkeypatch):
    """A container probed while stopped must be re-probed once it runs."""
    monkeypatch.setattr(ds.subprocess, 'run', _fake_run(has_psql=False))
    DatabaseService.docker_is_postgres('app-db-1')
    run = _fake_run(has_psql=True)
    monkeypatch.setattr(ds.subprocess, 'run', run)
    assert DatabaseService.docker_is_postgres('app-db-1') is True
    DatabaseService.docker_is_postgres('app-db-1')
    assert len(run.calls) == 1


def test_tables_are_listed_with_psql_as_the_app_user(monkeypatch):
    run = _fake_run(stdout='bookings\t12\nsites\t3\n')
    monkeypatch.setattr(ds.subprocess, 'run', run)

    result = DatabaseService.docker_pg_get_tables('app-db-1', 'app', user='app')

    assert result == {
        'connected': True,
        'error': None,
        'tables': [{'name': 'bookings', 'rows': 12}, {'name': 'sites', 'rows': 3}],
    }
    cmd = run.calls[-1][0]
    assert cmd[:4] == ['docker', 'exec', 'app-db-1', 'psql']
    assert cmd[cmd.index('-U') + 1] == 'app'
    assert cmd[cmd.index('-d') + 1] == 'app'
    assert 'mysql' not in cmd and 'mariadb' not in cmd


def test_tables_report_a_failed_connection(monkeypatch):
    def run(cmd, *args, **kwargs):
        return _Result(2, stderr='psql: error: FATAL:  role "postgres" does not exist')
    monkeypatch.setattr(ds.subprocess, 'run', run)

    result = DatabaseService.docker_pg_get_tables('app-db-1', 'app')

    assert result['connected'] is False
    assert 'role "postgres" does not exist' in result['error']


def test_query_returns_columns_and_rows(monkeypatch):
    monkeypatch.setattr(ds.subprocess, 'run', _fake_run(stdout='id\tname\n1\t\n2\tPokhara\n'))

    result = DatabaseService.docker_pg_execute_query('app-db-1', 'app', 'SELECT id, name FROM sites', user='app')

    assert result['success'] is True
    assert result['columns'] == ['id', 'name']
    assert result['rows'] == [['1', None], ['2', 'Pokhara']]


def test_readonly_query_runs_in_a_read_only_session(monkeypatch):
    """`SELECT 1; DELETE ...` passes the first-word check; the server must
    still refuse the write."""
    run = _fake_run(stdout='?column?\n1\n')
    monkeypatch.setattr(ds.subprocess, 'run', run)

    DatabaseService.docker_pg_execute_query('app-db-1', 'app', 'SELECT 1', password='pw')

    cmd, env = run.calls[-1]
    assert cmd[cmd.index('PGOPTIONS') - 1] == '-e'
    assert env['PGOPTIONS'] == '-c default_transaction_read_only=on'
    assert env['PGPASSWORD'] == 'pw'
    assert 'pw' not in cmd


def test_write_query_is_refused_in_readonly_mode(monkeypatch):
    run = _fake_run()
    monkeypatch.setattr(ds.subprocess, 'run', run)

    result = DatabaseService.docker_pg_execute_query('app-db-1', 'app', 'DELETE FROM sites')

    assert result['success'] is False
    assert run.calls == []


def test_writable_query_has_no_read_only_session(monkeypatch):
    run = _fake_run()
    monkeypatch.setattr(ds.subprocess, 'run', run)

    DatabaseService.docker_pg_execute_query('app-db-1', 'app', 'DELETE FROM sites', readonly=False)

    cmd, env = run.calls[-1]
    assert 'PGOPTIONS' not in cmd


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
