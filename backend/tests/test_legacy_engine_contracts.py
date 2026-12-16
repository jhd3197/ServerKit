"""Compatibility with standalone 1.0 recipes from serverkit-templates@ff1befb."""
import json
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import pytest

from app.services import database_engine_service as engines
from app.services.service_connection_service import ServiceConnectionService
from app.services.template_service import TemplateService


@pytest.fixture
def install(tmp_path, monkeypatch):
    records = {}
    monkeypatch.setattr(TemplateService, 'get_config', lambda: {'installed': records})

    def make(tid, variables, version='1.0'):
        row = SimpleNamespace(id=len(records) + 1, name='store', app_type='docker',
                              root_path=str(tmp_path / str(len(records) + 1)), port=None,
                              server_id=None, created_at=None, status='running')
        records[str(row.id)] = dict(template_id=tid, template_version=version)
        if variables is not None:
            path = tmp_path / str(row.id)
            path.mkdir()
            (path / '.serverkit-template.json').write_text(json.dumps({
                **records[str(row.id)], 'variables': variables,
            }), encoding='utf-8')
        return row

    return make


@pytest.mark.parametrize('tid,image,port_key,port,password_key,db_key', [
    ('mysql', 'mysql:8.4', 'DB_PORT', 3306, 'MYSQL_ROOT_PASSWORD', 'MYSQL_DATABASE'),
    ('mariadb', 'mariadb:11', 'DB_PORT', 3306, 'MARIADB_ROOT_PASSWORD', 'MARIADB_DATABASE'),
    ('mongodb', 'mongo:8', 'DB_PORT', 27017, 'MONGO_PASSWORD', None),
    ('redis', 'redis:7-alpine', 'DB_PORT', 6379, 'REDIS_PASSWORD', None),
    ('influxdb', 'influxdb:2', 'HTTP_PORT', 8086, 'ADMIN_PASSWORD', 'BUCKET'),
    ('meilisearch', 'getmeili/meilisearch:v1.56', 'HTTP_PORT', 7700, 'MASTER_KEY', None),
])
def test_standalone_contract_keeps_published_bind_and_private_credentials(
        install, tid, image, port_key, port, password_key, db_key):
    secret = 'synthetic@/value%'
    values = {port_key: '19123', password_key: secret}
    if db_key:
        values[db_key] = 'storedb'
    if tid == 'mongodb':
        values['MONGO_USER'] = 'custom-admin'
    if tid in ('mysql', 'mariadb'):
        values[tid.upper() + '_PASSWORD'] = 'different-app-password'
    row = install(tid, values)
    template = engines.installed_template(row)
    assert template['compose']['services'][tid]['image'] == image
    assert not engines.default_remove_data(row)
    metadata = TemplateService.engine_metadata(template)
    assert metadata['database_var'] == db_key
    listing = engines._describe_instance(row, tid, template, metadata, live_status=False)
    assert listing['template_version'] == '1.0'
    assert listing['port'] == 19123
    assert listing['exposed_public'] is True
    assert listing['variables'] == {port_key: '19123', 'BIND_ADDRESS': '0.0.0.0'}
    assert listing['has_secret']
    serialized = json.dumps([template, listing])
    assert secret not in serialized and 'different-app-password' not in serialized
    props = ServiceConnectionService.spec(row)['properties']
    assert props['port'] == str(port)
    assert props['password'] == secret
    if tid in ('mysql', 'mariadb', 'mongodb', 'redis'):
        url = urlparse(props['url'])
        assert url.port == port and unquote(url.password) == secret
        if tid in ('mysql', 'mariadb'):
            assert props['username'] == 'root' and props['database'] == 'storedb'
        if tid == 'mongodb':
            assert url.username == 'custom-admin'


@pytest.mark.parametrize('variables', [None, {}, {'DB_PORT': 'invalid'}, {'DB_PORT': '70000'}])
def test_missing_or_incomplete_marker_never_claims_private_or_offers_empty_credentials(
        install, variables):
    row = install('mysql', variables)
    template = engines.installed_template(row)
    listing = engines._describe_instance(
        row, 'mysql', template, TemplateService.engine_metadata(template), live_status=False)
    assert listing['exposed_public'] is None and listing['port'] is None
    assert not listing['has_secret']
    assert ServiceConnectionService.spec(row) is None
    assert not engines.default_remove_data(row)


def test_cache_does_not_mix_legacy_and_bundled_instances(install):
    old = install('mysql', {'MYSQL_ROOT_PASSWORD': 'old', 'DB_PORT': '19123'})
    current = install('mysql', {'DB_PASSWORD': 'new', 'PORT': '19124',
                                'BIND_ADDRESS': '127.0.0.1'}, version='8.4')
    cache = {}
    for row, key in [(old, 'MYSQL_ROOT_PASSWORD'), (current, 'DB_PASSWORD'),
                     (old, 'MYSQL_ROOT_PASSWORD')]:
        template = engines.installed_template(row, cache=cache)
        assert template['engine']['admin_password_var'] == key
    assert ServiceConnectionService.spec(current)['properties']['password'] == 'new'
