"""Resolve a reviewed site from archive metadata for both preview and execution."""
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re


class SiteImportError(ValueError):
    """Invalid input or a rejected operation (maps to HTTP 400)."""


def sites_for(analysis):
    """A site has one document root, possibly shared by several names."""
    roots = {}
    for row in analysis.get('domains', []):
        name = row['domain']
        root = row.get('docroot')
        key = str(PurePosixPath(root)) if root else ('missing', name)
        if key in roots:
            roots[key]['aliases'].append(name)
            continue
        php = row.get('php_version') or analysis.get('domain_php_versions', {}).get(name)
        if not php and (row.get('type') == 'primary' or not roots):
            php = analysis.get('php_version')
        roots[key] = dict(domain=name, docroot=root, aliases=[], php_version=php)
    return list(roots.values())


def _within(base, relative):
    base = Path(base).resolve()
    candidate = (base / relative).resolve()
    if not candidate.is_relative_to(base):
        raise SiteImportError('The selected path is outside the staged backup.')
    return candidate


def _site_path(analysis, extracted, site):
    if analysis.get('staged_docroot'):
        return _within(extracted, analysis['staged_docroot'])
    # Metadata paths on the old host must map to an explicit directory
    # beneath the staged account. Never fall back to copying the entire home.
    root = site['docroot'] or ''
    match = re.fullmatch(r'/home[^/]*/([^/]+)/(.+)', root)
    if (not match or '\\' in root or '..' in PurePosixPath(root).parts
            or PurePosixPath(match[2]).is_absolute()
            or not PurePosixPath(match[2]).parts):
        raise SiteImportError(f"No usable document root for {site['domain']}.")
    home = _within(extracted, analysis.get('source_root') or '.') / 'homedir'
    return _within(home, match[2])


def database_grants(user, selected):
    """Match whole database names. The db and db_shop grants are distinct."""
    grants = set()
    for statement in user.get('grants', []):
        match = re.search(r"""(?i)\bON\s+[\x60'"]?([a-z0-9_\\-]+)[\x60'"]?\s*\.\s*\*""",
                          statement)
        if match:
            name = match[1].replace('\\_', '_')
            if name in selected:
                grants.add(name)
    return grants


@dataclass
class Selection:
    plan: dict
    analysis: dict
    source: Path
    excluded: set

    def ignore(self, directory, entries):
        return [name for name in entries if (Path(directory) / name) in self.excluded]


def select_site(analysis, options, extracted):
    if not analysis:
        raise SiteImportError('Import has not been analysed yet')
    if not isinstance(options, dict):
        raise SiteImportError('Import options must be an object.')
    for key in ('skip_db', 'skip_crontab'):
        if key in options and not isinstance(options[key], bool):
            raise SiteImportError(f'{key} must be a boolean.')
    sites = sites_for(analysis)
    if not sites:
        raise SiteImportError('No site with a document root was found.')
    multi = len(sites) > 1
    domain = options.get('domain')
    if multi and not domain:
        raise SiteImportError('Select one site to import from this multi-site backup.')
    matches = [s for s in sites if not domain or domain in [s['domain'], *s['aliases']]]
    if len(matches) != 1:
        raise SiteImportError('Choose a domain from the analysed sites.')
    site = matches[0]
    source = _site_path(analysis, extracted, site)
    if not source.is_dir():
        raise SiteImportError(f"Document root missing for {site['domain']}.")
    excluded = set()
    skipped = []
    for other in sites:
        if other is site:
            continue
        skipped.extend([other['domain'], *other['aliases']])
        if other['docroot']:
            path = _site_path(analysis, extracted, other)
            if path.is_relative_to(source):
                excluded.add(path)
    if not any(p.is_file() for p in source.rglob('*')
               if not any(p.is_relative_to(folder) for folder in excluded)):
        raise SiteImportError('The selected document root has no site files.')

    databases = analysis.get('databases', [])
    available = [db['name'] for db in databases]
    names = options.get('databases')
    if options.get('skip_db'):
        names = []
    elif names is None and not multi:
        names = available
    elif not available and names in (None, []):
        names = []
    elif not names:
        raise SiteImportError('Select the databases for this site or skip database import.')
    if (not isinstance(names, list)
            or any(not isinstance(n, str) or n not in available for n in names)
            or len(names) != len(set(names))):
        raise SiteImportError('Choose databases from the analysed inventory.')
    chosen = [d for d in databases if d['name'] in names]
    if len(chosen) != len(names):
        raise SiteImportError('Duplicate database names in the archive are ambiguous.')
    for entry in chosen:
        name = entry['name']
        if (entry.get('engine') != 'mysql' or not re.fullmatch(r'[A-Za-z0-9_]{1,64}', name)
                or name.lower() in ('mysql', 'information_schema', 'performance_schema', 'sys')):
            raise SiteImportError(f'Database {name} cannot be imported. Review your selection.')
        dump = _within(extracted, entry.get('dump_path') or '')
        if not dump.is_file() or not dump.stat().st_size:
            raise SiteImportError(f'Missing or empty database dump for {name}.')

    warnings = list(analysis.get('unsupported', []))
    users = []
    omitted = []
    for user in analysis.get('db_users', []):
        if not names:
            break
        linked = analysis.get('database_users', {}).get(user['user'], [])
        if set(linked).intersection(names):
            users.append(dict(user, linked_databases=linked))
        elif (database_grants(user, names)
              or (not linked and not user.get('grants') and not multi
                  and len(names) == len(available))):
            users.append(user)
        else:
            omitted.append(user['user'])
    if omitted:
        warnings.append('Skipped users without matching database grants: ' + ', '.join(omitted))
    jobs = analysis.get('crontab', [])
    if multi and jobs:
        warnings.append('Account-wide scheduled jobs are excluded from multi-site imports.')
    cron = [] if multi or options.get('skip_crontab', True) else jobs
    if excluded:
        warnings.append('Nested document roots belonging to other sites are excluded.')
    plan = dict(site, databases=[d['name'] for d in chosen],
                skipped_databases=[n for n in available if n not in names],
                skipped_domains=skipped, cron_count=len(cron), warnings=warnings)
    scoped = dict(analysis, domains=[site], php_version=site['php_version'],
                  databases=chosen, db_users=users, crontab=cron)
    return Selection(plan, scoped, source, excluded)
