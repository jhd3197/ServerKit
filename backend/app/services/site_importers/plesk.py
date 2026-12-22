"""Plesk Linux full subscription exports.

The outer tar/zip contains backup_info_<date>.xml, backup_user-data_<date>
and databases/<name>/backup_sqldump_<date>. Only extract the chosen generation's
site files and MySQL archives. Do not import subscription credentials.
"""
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
import tarfile
import tempfile
import xml.etree.ElementTree as ET

from app.services.site_import_plan import SiteImportError
from .base import BaseSiteImporter


_INFO = re.compile(r'^(?P<prefix>.*_)?info(?P<date>_\d{10,14})?\.xml$')
_ARCHIVES = ('.tar', '.tar.gz', '.tgz', '.tzst', '.tar.zst')
_METADATA_LIMIT = 16 * 1024 ** 2
_DOMAIN = re.compile(r'[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)+')


def _metadata(base):
    # A subscription may be at the archive root, in a wrapper, or under
    # domains/<name>. Ignore .discovered/ and per-site metadata replicas.
    return [p for p in base.rglob('*info*.xml')
            if not {'.discovered', 'sites', 'databases'} & set(p.relative_to(base).parts[:-1])
            and re.search(r'(^|_)info(_\d+)*\.xml$', p.name) and p.is_file()]


def _xml(file):
    with file.open('rb') as stream:
        data = stream.read(_METADATA_LIMIT + 1)
    if len(data) > _METADATA_LIMIT:
        raise SiteImportError('Plesk subscription metadata exceeds 16 MB.')
    if b'<!DOCTYPE' in data or b'\0' in data:
        raise SiteImportError('Unsupported Plesk XML format.')
    try:
        root = ET.fromstring(data.decode('utf-8-sig'))
    except (ET.ParseError, UnicodeError) as exc:
        raise SiteImportError('Could not read Plesk subscription metadata.') from exc
    for item in root.iter():
        item.tag = item.tag.rsplit('}', 1)[-1]
        if item.tag == 'os-description' and item.get('type', 'unix') not in ('unix', 'linux'):
            raise SiteImportError('Use a Plesk Linux subscription backup.')
        if item.tag in ('dump-info', 'migration-dump', 'backup-info'):
            if (item.get('incremental') in ('1', 'true')
                    or item.get('dump-type') == 'incremental'
                    or item.get('content-included') == 'false'
                    or item.get('encrypted') in ('1', 'true')):
                raise SiteImportError('Use a full unencrypted Plesk subscription backup.')
    return root


def _one_archive(root, stem):
    candidates = [root / (stem + ext) for ext in _ARCHIVES]
    found = [file for file in candidates if file.is_file()]
    if len(found) != 1:
        raise SiteImportError(
            f'Expected one complete {stem} archive. Export a full, unsplit Plesk subscription.')
    return found[0]


@contextmanager
def _stream(path):
    if path.suffix not in ('.tzst', '.zst'):
        yield None  # tarfile handles plain and gzip-compressed archives.
        return
    try:
        from compression import zstd
    except ImportError:
        from backports import zstd
    try:
        with zstd.open(path, 'rb') as stream:
            yield stream
    except zstd.ZstdError as exc:
        raise SiteImportError(f'Could not decompress Plesk archive {path.name}.') from exc


def _extract(path, target, remaining, warnings):
    """Stream nested tar members through the same filters as the outer archive."""
    from app.services.site_import_service import SiteImportService

    try:
        with _stream(path) as source, tarfile.open(path, 'r|*', fileobj=source) as tar:
            for member in SiteImportService._safe_members(tar, warnings):
                remaining -= member.size
                if remaining < 0:
                    raise SiteImportError('Expanded Plesk contents exceed the 20 GB size limit.')
                tar.extract(member, target, filter='data')
    except (OSError, EOFError, tarfile.TarError) as exc:
        raise SiteImportError(f'Could not unpack Plesk archive {path.name}.') from exc
    return remaining


def _site(node, hosting, username, primary):
    domain = node.get('name', '')
    root = hosting.get('www-root', '')
    if (not _DOMAIN.fullmatch(domain)
            or not root or root.startswith('/') or '..' in PurePosixPath(root).parts
            or not PurePosixPath(root).parts or '\\' in root or ':' in root):
        raise SiteImportError('Plesk site has no usable domain or document root.')
    handler = (hosting.get('php-handler-id') or hosting.get('php-version')
               or hosting.findtext('.//php-handler-id') or '')
    match = re.search(r'(?:php)?(\d)\.?(\d{1,2})', handler)
    return {
        'domain': domain,
        'docroot': f'/home/{username}/{PurePosixPath(root)}',
        'type': 'primary' if primary else 'secondary',
        'php_version': f'{match[1]}.{match[2]}' if match else None,
    }


class PleskImporter(BaseSiteImporter):
    format = 'plesk'

    def detect(self, extracted_dir):
        return any(p.name.startswith('backup_info') or any(p.parent.glob('*user-data*'))
                   for p in _metadata(Path(extracted_dir)))

    def analyze(self, extracted_dir):
        from app.services.site_import_service import MAX_ARCHIVE_BYTES

        base = Path(extracted_dir)
        infos = _metadata(base)
        if len(infos) != 1 or not (parts := _INFO.fullmatch(infos[0].name)):
            raise SiteImportError('Choose one full Plesk Linux subscription backup.')
        info = infos[0]
        xml = _xml(info)
        domains = list(xml.iter('domain'))
        if len(domains) != 1:
            raise SiteImportError('Expected one Plesk domain subscription.')
        domain = domains[0]
        hosting = domain.find('phosting')
        if hosting is None:
            raise SiteImportError('The Plesk subscription has no physical website hosting.')
        sysuser = hosting.find('.//sysuser')
        username = sysuser.get('name') if sysuser is not None else None
        if not username or not re.fullmatch(r'[\w.@-]+', username):
            username = 'plesk'
        report = self._empty_report(self.format)
        report['account_user'] = username
        report['domains'].append(_site(domain, hosting, username, True))
        for site in domain.iter('site'):
            child = site.find('phosting')
            if child is None:
                raise SiteImportError('An additional Plesk site has no document root.')
            report['domains'].append(_site(site, child, username, False))
        report['php_version'] = report['domains'][0]['php_version']

        prefix, date = parts['prefix'] or '', parts['date'] or ''
        content = _one_archive(info.parent, f'{prefix}user-data{date}')
        stage = Path(tempfile.mkdtemp(prefix='plesk-', dir=base))
        home = stage / 'homedir'
        remaining = _extract(content, home, MAX_ARCHIVE_BYTES, report['warnings'])
        for site in report['domains']:
            folder = site['docroot'].split('/', 3)[3]
            if not (home / folder).is_dir():
                raise SiteImportError(f"Document root missing for {site['domain']}.")
        report['source_root'] = stage.relative_to(base).as_posix()
        report['homedir_present'] = True

        db_root = info.parent / 'databases'
        records = list(domain.iter('database'))
        databases = {d.get('name'): d.get('type', '').lower() for d in records}
        if len(databases) != len(records):
            raise SiteImportError('Multiple Plesk databases share a name. Choose one subscription.')
        for name, engine in databases.items():
            if not name or not re.fullmatch(r'[\w.-]+', name) or name in ('.', '..'):
                raise SiteImportError('Invalid Plesk database name.')
            if engine not in ('mysql', 'mariadb'):
                report['unsupported'].append(f'Database {name} skipped. Only MySQL is supported.')
                continue
            archive = _one_archive(db_root / name, f'{prefix}sqldump{date}')
            target = stage / 'databases' / name
            remaining = _extract(archive, target, remaining, report['warnings'])
            dumps = [p for p in target.rglob('*') if p.is_file()]
            if len(dumps) != 1 or not dumps[0].stat().st_size:
                raise SiteImportError(f'Expected one MySQL dump for Plesk database {name}.')
            report['databases'].append({
                'name': name,
                'engine': 'mysql',
                'dump_path': dumps[0].relative_to(base).as_posix(),
                'size': dumps[0].stat().st_size,
            })
        if db_root.is_dir() and any(p.name not in databases for p in db_root.iterdir()
                                    if p.is_dir()):
            raise SiteImportError('A Plesk database archive cannot be matched to its metadata.')
        if report['databases']:
            report['unsupported'].append(
                'Plesk database users are skipped. Configure database access before deployment.')
        report['unsupported'].append(
            'Mail, DNS zones, scheduled tasks and hosting settings remain with Plesk.')
        return report
