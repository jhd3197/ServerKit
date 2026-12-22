"""Plesk Linux full subscription import, from synthetic archives through staging."""
import io
from pathlib import Path
import tarfile
import zipfile

import pytest

from app.services.site_import_service import SiteImportError, SiteImportService
from app.services.site_importers import detect_format, get_importer
from test_site_import import FakeDb, _admin_user, apps_dir, imports_base  # noqa: F401

try:
    from compression import zstd
except ImportError:
    from backports import zstd

STAMP = '2501120422'
INFO = f'backup_info_{STAMP}.xml'
SITE = f'backup_user-data_{STAMP}'
DB = f'databases/wp_store/backup_sqldump_{STAMP}'
SQL = b'CREATE TABLE posts (id INT); INSERT INTO posts VALUES (73);'
XML = """<?xml version="1.0"?>
<migration-dump dump-version="18.0.41" content-included="true" dump-format="panel">
  <dump-info><os-description type="unix"/></dump-info>
  <domain name="shop.example.org">
    <phosting www-root="httpdocs" php-handler-id="plesk-php83-fpm">
      <preferences>
        <sysuser name="shop" home="/var/www/vhosts/shop.example.org"/>
      </preferences>
    </phosting>
    <databases>
      <database type="mysql" name="wp_store"><dbuser name="legacy"/></database>
    </databases>
  </domain>
</migration-dump>"""


def _pack(files, ext):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz' if ext == '.tgz' else 'w') as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return zstd.compress(buf.getvalue()) if ext == '.tzst' else buf.getvalue()


def _subscription(root, ext='.tgz', xml=XML):
    root.mkdir(parents=True, exist_ok=True)
    (root / INFO).write_text(xml, encoding='utf-8')
    (root / (SITE + ext)).write_bytes(_pack({
        './httpdocs/index.php': b'shop',
        'blog/index.php': b'blog',
        'private/settings': b'not a site',
    }, ext))
    dump = root / (DB + ext)
    dump.parent.mkdir(parents=True)
    dump.write_bytes(_pack({f'backup_sqldump_{STAMP}': SQL}, ext))
    return root


@pytest.mark.parametrize('ext', ['.tar', '.tgz', '.tzst'])
def test_recognise_and_stage_subscription(tmp_path, ext):
    _subscription(tmp_path / 'wrapper' / 'domains' / 'shop.example.org', ext)
    fmt, importer = detect_format(tmp_path)
    assert fmt == 'plesk'
    report = importer.analyze(tmp_path)
    assert report['format'] == 'plesk'
    assert report['domains'] == [{
        'domain': 'shop.example.org', 'type': 'primary',
        'docroot': '/home/shop/httpdocs', 'php_version': '8.3',
    }]
    assert report['db_users'] == report['crontab'] == []
    assert 'database users' in ' '.join(report['unsupported'])
    assert len(report['databases']) == 1
    dump = report['databases'][0]
    assert dump['name'] == 'wp_store'
    assert dump['engine'] == 'mysql'
    assert (tmp_path / dump['dump_path']).read_bytes() == SQL
    assert (tmp_path / report['source_root'] / 'homedir/httpdocs/index.php').read_bytes() == b'shop'


@pytest.mark.parametrize('source,extension', [('auto', '.tar'), ('plesk', '.zip')])
@pytest.mark.usefixtures('imports_base', 'apps_dir')
def test_subscription_to_app(app, tmp_path, monkeypatch, source, extension):
    from app.models import Application
    fake_db = FakeDb().install(monkeypatch)
    subscription = _subscription(tmp_path / 'site', '.tzst')
    archive = Path(SiteImportService.uploads_dir()) / ('site' + extension)
    if extension == '.tar':
        with tarfile.open(archive, 'w') as tar:
            tar.add(subscription, arcname='wrapper')
    else:
        with zipfile.ZipFile(archive, 'w') as zf:
            for file in subscription.rglob('*'):
                if file.is_file():
                    zf.write(file, file.relative_to(subscription))
    imp = SiteImportService.create(
        source, {'upload_path': 'uploads/' + archive.name}, user_id=_admin_user(app).id)
    SiteImportService.analyze(imp)
    assert imp.source_type == 'plesk'
    SiteImportService.run(imp)
    assert imp.status == 'completed', imp.error
    result = imp.get_result()
    assert result['deployment_required']
    assert result['plan']['domain'] == 'shop.example.org'
    site = Application.query.get(result['app_id'])
    assert site.status == 'stopped'
    assert site.php_version == '8.3'
    assert [p.name for p in Path(site.root_path).iterdir()] == ['index.php']
    assert (Path(site.root_path) / 'index.php').read_bytes() == b'shop'
    [restore] = fake_db.named('mysql_restore')
    assert restore[1][0] == 'wp_store'
    assert Path(restore[1][1]).read_bytes() == SQL
    assert not fake_db.named('mysql_create_user')


def test_secondary_root_needs_review(tmp_path):
    from app.services.site_import_plan import select_site

    extra = '<sites><site name="blog.example.org"><phosting www-root="blog"/></site></sites>'
    _subscription(tmp_path, xml=XML.replace('</domain>', extra + '</domain>'))
    report = get_importer('plesk').analyze(tmp_path)
    with pytest.raises(SiteImportError, match='Select one site'):
        select_site(report, {}, tmp_path)
    choice = select_site(report, {'domain': 'blog.example.org', 'skip_db': True}, tmp_path)
    assert (choice.source / 'index.php').read_bytes() == b'blog'
    assert choice.plan['skipped_databases'] == ['wp_store']
    assert choice.plan['skipped_domains'] == ['shop.example.org']


@pytest.mark.parametrize('old,new,reason', [
    ('www-root="httpdocs"', 'www-root="missing"', 'Document root missing'),
    ('www-root="httpdocs"', 'www-root=""', 'document root'),
    ('dump-format="panel"', 'incremental="true"', 'full unencrypted'),
    ('content-included="true"', 'content-included="false"', 'full unencrypted'),
    ('type="unix"', 'type="windows"', 'Linux'),
    ('dump-format="panel"', 'encrypted="true"', 'full unencrypted'),
    ('<domain name=', '<domain/><domain name=', 'one Plesk'),
    ('<migration-dump ', '<malformed ', 'metadata'),
    ('name="wp_store"', 'name="new_db"', 'one complete'),
])
def test_incomplete_metadata_cannot_proceed(tmp_path, old, new, reason):
    _subscription(tmp_path, xml=XML.replace(old, new))
    with pytest.raises(SiteImportError, match=reason):
        get_importer('plesk').analyze(tmp_path)


def test_skip_other_database_engines(tmp_path):
    _subscription(tmp_path, xml=XML.replace('"mysql"', '"postgresql"'))
    report = get_importer('plesk').analyze(tmp_path)
    assert report['databases'] == []
    assert any('wp_store skipped' in msg for msg in report['unsupported'])


def test_missing_xml_and_multiple_snapshots(tmp_path):
    importer = get_importer('plesk')
    assert not importer.detect(tmp_path)
    _subscription(tmp_path / 'one')
    _subscription(tmp_path / 'two')
    with pytest.raises(SiteImportError, match='one full'):
        importer.analyze(tmp_path)


def test_nested_size_cap_is_shared(tmp_path, monkeypatch):
    _subscription(tmp_path)
    monkeypatch.setattr('app.services.site_import_service.MAX_ARCHIVE_BYTES', len(SQL) + 1)
    with pytest.raises(SiteImportError, match='size limit'):
        get_importer('plesk').analyze(tmp_path)


def test_incomplete_or_mixed_database_dump_rejected(tmp_path):
    _subscription(tmp_path, '.tzst')
    dump = tmp_path / (DB + '.tzst')
    dump.write_bytes(b'not zstd')
    with pytest.raises(SiteImportError, match='Plesk archive'):
        get_importer('plesk').analyze(tmp_path)
    dump.write_bytes(_pack({'first.sql': SQL, 'other.sql': SQL}, '.tzst'))
    with pytest.raises(SiteImportError, match='one MySQL dump'):
        get_importer('plesk').analyze(tmp_path)


def test_unknown_dump_requires_review(tmp_path):
    _subscription(tmp_path)
    (tmp_path / 'databases' / 'extra').mkdir()
    with pytest.raises(SiteImportError, match='matched to its metadata'):
        get_importer('plesk').analyze(tmp_path)
