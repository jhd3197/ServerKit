#!/usr/bin/env python3
"""Measure the repository against scripts/freshness-policy.yml.

Things went stale here without anyone deciding they should: dependency PRs sat
red for a week, a release run failed and nothing shipped, and it took a user's
bug report to learn that new sites were still created on a database line its
vendor had stopped supporting. None of that was a hard problem. There was
simply no written target, so nothing could say "this is behind".

The policy file is that target. This script reads it, asks the public sources
of truth (PyPI, the npm registry, endoflife.date, Docker Hub, the GitHub API)
what is current, and reports every item outside the policy. It changes
nothing; the report is the product.

    python scripts/check-freshness.py
    python scripts/check-freshness.py --markdown report.md --json report.json
    python scripts/check-freshness.py --only images,releases
    python scripts/check-freshness.py --only images --registry-templates ../serverkit-templates/templates

Exit code is 1 when anything is behind, 0 otherwise (``--exit-zero`` to always
exit 0). A source that could not be reached is reported as "could not be
checked" and never as current: a check that fails open reads green forever.

Set GITHUB_TOKEN (or GH_TOKEN) to lift the GitHub API's anonymous rate limit.
"""
import argparse
import ast
import concurrent.futures
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY = Path(__file__).with_name('freshness-policy.yml')
USER_AGENT = 'serverkit-freshness-check'

BEHIND, ENDING, HELD, UNKNOWN, OK = 'behind', 'ending', 'held', 'unknown', 'ok'
AREAS = ('python', 'npm', 'images', 'releases', 'pulls')

# Registries that hand out anonymous pull tokens, so their full tag lists can
# be read without an account: registry -> (token URL, API base).
REGISTRIES = {
    'docker.io': ('https://auth.docker.io/token?service=registry.docker.io'
                  '&scope=repository:{repository}:pull', 'https://registry-1.docker.io'),
    'ghcr.io': ('https://ghcr.io/token?scope=repository:{repository}:pull', 'https://ghcr.io'),
}


@dataclass
class Finding:
    area: str
    name: str
    status: str
    have: str = ''
    latest: str = ''
    why: str = ''
    where: list = field(default_factory=list)
    # 'major' findings are the ones a hold may cover; see apply_hold().
    kind: str = ''


class FetchError(Exception):
    pass


class Fetcher:
    """GET a URL as JSON. One retry, because a daily job that reports half the
    catalog as unknown over a single 502 teaches people to ignore it."""

    def __init__(self, token=None, timeout=25):
        self.token = token
        self.timeout = timeout

    def json(self, url):
        headers = {}
        if self.token and url.startswith('https://api.github.com/'):
            headers['Authorization'] = f'Bearer {self.token}'
        return self._get(url, headers)[0]

    def tags(self, registry, repository, *, page_limit=100):
        """Every tag of an image, from the registry's own v2 API with an
        anonymous pull token, following its pagination. Docker Hub's web API
        lists only the most recent pushes, so an old pin looks current there."""
        if type(page_limit) is not int or not 1 <= page_limit <= 500:
            raise FetchError('registry page limit must be an integer from 1 to 500')
        auth, base = REGISTRIES[registry]
        response = self.json(auth.format(repository=repository))
        token = response.get('token') if isinstance(response, dict) else None
        if not isinstance(token, str) or not token:
            raise FetchError('no pull token')
        endpoint = f'{base}/v2/{repository}/tags/list'
        url, tags = endpoint + '?n=1000', []
        visited = set()
        for _ in range(page_limit):
            if url in visited:
                raise FetchError('repeated registry pagination link')
            visited.add(url)
            data, link = self._get(url, {'Authorization': f'Bearer {token}'})
            page = data.get('tags') if isinstance(data, dict) else None
            if not isinstance(page, list) or not all(isinstance(t, str) for t in page):
                raise FetchError('invalid tag list')
            tags.extend(page)
            following = re.search(r'<([^>]+)>\s*;\s*rel="next"', link or '')
            if not following:
                if not tags:
                    raise FetchError('empty tag list')
                return tags
            url = urllib.parse.urljoin(url, following.group(1))
            if url.partition('?')[0] != endpoint:
                raise FetchError('unexpected registry pagination link')
        raise FetchError(f'tag list runs past {page_limit} pages')

    def _get(self, url, extra_headers):
        """``(parsed JSON, Link header)``."""
        headers = {'User-Agent': USER_AGENT, 'Accept': 'application/json', **extra_headers}
        last = None
        for attempt in range(2):
            try:
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response), response.headers.get('Link')
            except urllib.error.HTTPError as exc:
                last = f'HTTP {exc.code}'
                if exc.code not in (429, 500, 502, 503, 504):
                    break
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
                last = str(getattr(exc, 'reason', exc))
            if attempt == 0:
                time.sleep(2)
        raise FetchError(last or 'request failed')


def fetch_all(fetcher, urls):
    """{url: parsed JSON, or the FetchError that stopped it}."""
    urls = sorted(set(urls))

    def one(url):
        try:
            return fetcher.json(url)
        except FetchError as exc:
            return exc

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return dict(zip(urls, pool.map(one, urls)))


# ---- versions and dates ---------------------------------------------------

_VERSION = re.compile(r'v?(\d+(?:\.\d+)*)')


def parse_version(text):
    """'v1.2.3' -> (1, 2, 3); None for anything that is not a plain release
    (pre-releases, dev builds, date stamps), which are never a target."""
    match = _VERSION.fullmatch(str(text).strip())
    return tuple(int(part) for part in match.group(1).split('.')) if match else None


def parse_date(text):
    if not isinstance(text, str) or len(text) < 10:
        return None
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return None


def assess_releases(current, releases, today, grace, major_grace):
    """Compare a pinned version with what has been released since.

    ``releases`` is {version: date first published (or None)}. Returns
    ``(status, latest, why, kind)``. A release counts against the pin only
    once it has been out longer than the grace period, measured from the
    OLDEST release that is newer than the pin: three patches in a week must
    not restart the clock each time.
    """
    have = parse_version(current)
    if have is None:
        return UNKNOWN, '', f'cannot read {current!r} as a version', ''
    newer = {}
    for version, published in releases.items():
        parsed = parse_version(version)
        if parsed and parsed > have:
            newer[parsed] = (version, published)
    if not newer:
        return OK, current, '', ''
    latest = newer[max(newer)][0]

    # A date-stamped tag (231128) is one number; every later stamp is simply
    # a newer build, not a "new major".
    stamped = len(have) == 1 and have[0] >= 10000
    same_line = {k: v for k, v in newer.items() if k[0] == have[0] or stamped}
    next_major = min(k[0] for k in newer)
    next_line = {k: v for k, v in newer.items() if k[0] == next_major and next_major > have[0]}

    for group, limit, kind in ((same_line, grace, 'update'), (next_line, major_grace, 'major')):
        if not group:
            continue
        dates = [published for _, published in group.values() if published]
        target = group[max(group)][0]
        if not dates:
            return UNKNOWN, target, f'{target} exists but has no release date', kind
        age = (today - min(dates)).days
        if age > limit:
            what = f'a new major ({target})' if kind == 'major' else target
            return BEHIND, target, f'{what} has been available {age} days (limit {limit})', kind
    return OK, latest, f'{latest} is available, inside the grace period', ''


def find_hold(holds, name):
    for hold in holds or []:
        if name == hold.get('name') or name in (hold.get('also') or []):
            return hold
    return None


def apply_hold(finding, hold, today, majors_only=True):
    """A hold turns "behind" into "held" until its review date, then it is
    behind again: a decision to wait is not a decision to forget."""
    if not hold or finding.status != BEHIND or (majors_only and finding.kind != 'major'):
        return finding
    review_by = hold.get('review_by')
    review_by = review_by if isinstance(review_by, dt.date) else parse_date(str(review_by or ''))
    reason = ' '.join(str(hold.get('reason') or 'held').split())
    if review_by and review_by < today:
        finding.why = f'hold expired {review_by} ({reason}); {finding.why}'
        return finding
    finding.status = HELD
    finding.why = reason + (f' Review by {review_by}.' if review_by else '')
    return finding


# ---- packages -------------------------------------------------------------

_REQUIREMENT = re.compile(r'^([A-Za-z0-9][A-Za-z0-9_.\-]*)(?:\[[^\]]*\])?==([^\s;#]+)')


def read_requirements(path):
    """{name: pinned version} for exact pins. Ranges (``>=``) float on install
    and have nothing to be behind."""
    pins = {}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        match = _REQUIREMENT.match(line.strip())
        if match:
            pins[match.group(1)] = match.group(2)
    return pins


def pypi_releases(data):
    releases = {}
    for version, files in (data.get('releases') or {}).items():
        live = [f for f in files or [] if not f.get('yanked')]
        dates = [parse_date(f.get('upload_time_iso_8601') or f.get('upload_time')) for f in live]
        dates = [d for d in dates if d]
        if live:
            releases[version] = min(dates) if dates else None
    return releases


def check_python(policy, root, fetcher, today):
    rules = policy.get('packages') or {}
    source = 'backend/requirements.txt'
    pins = read_requirements(root / source)
    urls = {name: f'https://pypi.org/pypi/{urllib.parse.quote(name)}/json' for name in pins}
    fetched = fetch_all(fetcher, urls.values())
    findings = []
    for name, current in sorted(pins.items()):
        data = fetched[urls[name]]
        if isinstance(data, FetchError):
            findings.append(Finding('python', name, UNKNOWN, current, why=f'PyPI: {data}', where=[source]))
            continue
        status, latest, why, kind = assess_releases(
            current, pypi_releases(data), today,
            rules.get('grace_days', 14), rules.get('major_grace_days', 60))
        finding = Finding('python', name, status, current, latest, why, [source], kind)
        findings.append(apply_hold(finding, find_hold(rules.get('hold'), name), today))
    return findings


def npm_releases(data):
    """Releases at or below the ``latest`` dist-tag: packages publish
    backports and previews above it that nobody should be told to install."""
    ceiling = parse_version((data.get('dist-tags') or {}).get('latest', ''))
    releases = {}
    for version, published in (data.get('time') or {}).items():
        parsed = parse_version(version)
        if parsed and (ceiling is None or parsed <= ceiling):
            releases[version] = parse_date(published)
    return releases


def read_npm_pins(root):
    """{name: installed version} from the lockfile, for every direct
    dependency. package.json holds ranges; the lockfile is what ships."""
    manifest = json.loads((root / 'frontend/package.json').read_text(encoding='utf-8'))
    lock = json.loads((root / 'frontend/package-lock.json').read_text(encoding='utf-8'))
    packages = lock.get('packages') or {}
    pins = {}
    for section in ('dependencies', 'devDependencies', 'optionalDependencies'):
        for name in manifest.get(section) or {}:
            installed = (packages.get(f'node_modules/{name}') or {}).get('version')
            if installed:
                pins[name] = installed
    return pins


def check_npm(policy, root, fetcher, today):
    rules = policy.get('packages') or {}
    source = 'frontend/package.json'
    pins = read_npm_pins(root)
    urls = {name: 'https://registry.npmjs.org/' + urllib.parse.quote(name, safe='@')
            for name in pins}
    fetched = fetch_all(fetcher, urls.values())
    findings = []
    for name, current in sorted(pins.items()):
        data = fetched[urls[name]]
        if isinstance(data, FetchError):
            findings.append(Finding('npm', name, UNKNOWN, current, why=f'npm: {data}', where=[source]))
            continue
        status, latest, why, kind = assess_releases(
            current, npm_releases(data), today,
            rules.get('grace_days', 14), rules.get('major_grace_days', 60))
        finding = Finding('npm', name, status, current, latest, why, [source], kind)
        findings.append(apply_hold(finding, find_hold(rules.get('hold'), name), today))
    return findings


# ---- images ---------------------------------------------------------------

_VARIABLE = re.compile(r'\$\{(\w+)(?::?-([^}]*))?\}')
_FROM = re.compile(r'^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?', re.I | re.M)
_TAG_VERSION = re.compile(r'v?(\d+(?:\.\d+)*)')


def _substitute(text, defaults):
    return _VARIABLE.sub(
        lambda m: defaults.get(m.group(1)) or m.group(2) or m.group(0), str(text))


def dockerfile_bases(text, defaults=None):
    """Base images a Dockerfile builds on, minus references to its own stages."""
    stages, bases = set(), []
    for match in _FROM.finditer(text):
        image = _substitute(match.group(1), defaults or {})
        if image.lower() != 'scratch' and image not in stages:
            bases.append(image)
        if match.group(2):
            stages.add(match.group(2))
    return bases


def template_images(template):
    """Every image a template pulls: service images, and the bases of any
    Dockerfile it ships (a locally built service image has no tag to check;
    its FROM line is where the version lives)."""
    defaults = {v.get('name'): str(v.get('default') or '')
                for v in template.get('variables') or [] if isinstance(v, dict)}
    images = []
    services = ((template.get('compose') or {}).get('services') or {})
    for service in services.values():
        image = (service or {}).get('image') if isinstance(service, dict) else None
        if image:
            images.append(_substitute(image, defaults))
    for item in template.get('files') or []:
        content = (item or {}).get('content') if isinstance(item, dict) else None
        if content and 'FROM' in content:
            images.extend(dockerfile_bases(content, defaults))
    return [image for image in images if '$' not in image]


_IMAGE_LINE = re.compile(r'''^[ \t]*image:[ \t]*["']?([^\s"'#]+)''', re.M)


def embedded_images(text):
    """Read generated Compose snippets and literal *_IMAGE constants without
    importing or executing a service module."""
    images = _IMAGE_LINE.findall(text)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        tree = None  # A source can also be a non-Python Compose snippet.
    if tree:
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if (any(isinstance(t, ast.Name) and t.id.endswith('_IMAGE') for t in targets)
                    and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
                images.append(node.value.value)
    return [image for image in images if image and '$' not in image and '{' not in image]


def parse_image(reference):
    """'ghcr.io/org/app:v1.2@sha256:..' -> ('ghcr.io', 'org/app', 'v1.2')."""
    reference = reference.split('@', 1)[0]
    tag = ''
    if ':' in reference.rsplit('/', 1)[-1]:
        reference, tag = reference.rsplit(':', 1)
    first, _, rest = reference.partition('/')
    if rest and ('.' in first or ':' in first or first == 'localhost'):
        registry, repository = first, rest
    else:
        registry, repository = 'docker.io', reference
    if registry == 'docker.io' and repository.startswith('library/'):
        repository = repository[len('library/'):]
    return registry, repository, tag


def collect_images(policy, root):
    """{image reference: sorted list of where it is used}."""
    rules = policy.get('images') or {}
    used = {}
    templates = root / rules.get('templates', 'backend/templates')
    registry = rules.get('registry_templates')
    catalogs = [('', templates)]
    if registry and (root / registry).resolve() != templates.resolve():
        catalogs = [('bundle/', templates), ('registry/', root / registry)]
    for prefix, directory in catalogs:
        paths = sorted([*directory.glob('*.yaml'), *directory.glob('*.yml')])
        if prefix and not paths:
            raise ValueError(f'No template YAML found in {directory}')
        for path in paths:
            try:
                template = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
            except yaml.YAMLError as exc:
                raise ValueError(f'Cannot read template {path}') from exc
            if not isinstance(template, dict):
                raise ValueError(f'Expected a template mapping in {path}')
            label = prefix + path.stem
            if template.get('installable') is False:
                label += ' (paused)'
            for image in template_images(template):
                used.setdefault(image, set()).add(label)
    for name in rules.get('dockerfiles') or []:
        path = root / name
        if path.is_file():
            for image in dockerfile_bases(path.read_text(encoding='utf-8')):
                used.setdefault(image, set()).add(name)
    for name in rules.get('sources') or []:
        path = root / name
        if path.is_file():
            for image in embedded_images(path.read_text(encoding='utf-8')):
                used.setdefault(image, set()).add(path.name)
    return {image: sorted(where) for image, where in used.items()}


def _ended(cycle, today):
    eol = cycle.get('eol')
    if eol is True:
        return True
    date = parse_date(eol)
    return bool(date and date <= today)


def _cycle_keys(cycles):
    keyed = [(parse_version(str(c.get('cycle', ''))), c) for c in cycles]
    return [(key, c) for key, c in keyed if key]


def pick_cycle(cycles, version, today):
    """The release line a tag belongs to.

    ``8.4.3`` and ``8.4`` are line 8.4. A major-only tag (``mongo:7``) floats
    across every line of that major, so it is judged by the line with the
    longest support left: the tag is only stale once all of them have ended.
    Judging it by the newest line instead condemned ``mongo:7`` for a
    short-lived 7.3 that the tag never pointed at for long.
    """
    keyed = _cycle_keys(cycles)
    exact = [(key, c) for key, c in keyed if version[:len(key)] == key]
    if exact:
        return max(exact, key=lambda item: len(item[0]))[1]
    floating = [(key, c) for key, c in keyed if key[:len(version)] == version]
    if not floating:
        return None

    def support_left(item):
        key, cycle = item
        if _ended(cycle, today):
            return (0, dt.date.min, key)
        return (1, parse_date(cycle.get('eol')) or dt.date.max, key)

    return max(floating, key=support_left)[1]


def assess_cycle(cycles, version, today, rules):
    """``(status, latest, why)`` for one product version against its vendor's
    support calendar."""
    parsed = parse_version(version)
    cycle = pick_cycle(cycles, parsed, today) if parsed else None
    supported = [c for c in cycles if not _ended(c, today)]
    suggestion = next((c for c in supported if c.get('lts')), supported[0] if supported else None)
    suggest = ''
    if suggestion:
        suggest = str(suggestion.get('cycle')) + (' (LTS)' if suggestion.get('lts') else '')
    if cycle is None:
        # The calendar drops lines long after they end. Older than everything
        # it still lists is not "unknown", it is the oldest thing in the room.
        keys = [key for key, _ in _cycle_keys(cycles)]
        if parsed and keys and parsed < min(keys):
            return BEHIND, suggest, f'{version} is older than every release line still listed'
        return UNKNOWN, '', f'endoflife.date has no release line for {version}'
    eol = parse_date(cycle.get('eol'))
    if _ended(cycle, today):
        when = f' on {eol}' if eol else ''
        return BEHIND, suggest, f'vendor support for {cycle.get("cycle")} ended{when}'
    if eol and (eol - today).days <= rules.get('eol_warning_days', 120):
        return ENDING, suggest, (f'vendor support for {cycle.get("cycle")} ends {eol} '
                                 f'(in {(eol - today).days} days)')
    latest = str(cycle.get('latest') or '')
    newest = parse_version(latest)
    if len(parsed) >= 3 and newest and newest > parsed:
        released = parse_date(cycle.get('latestReleaseDate'))
        limit = rules.get('grace_days', 14)
        if released is None:
            return UNKNOWN, latest, f'{latest} exists but has no release date'
        age = (today - released).days
        if age > limit:
            return BEHIND, latest, f'{latest} has been available {age} days (limit {limit})'
        return OK, latest, f'{latest} is available, inside the grace period'
    return OK, latest or str(cycle.get('cycle')), ''


def _tag_shape(tag):
    """Tags shaped like ``tag``: same ``v`` prefix, suffix and number of
    version parts. ``7.2.11-alpine`` matches ``7.2.15-alpine``, not ``7.2.15``."""
    match = _TAG_VERSION.match(tag)
    prefix = 'v' if tag.startswith('v') else ''
    parts, suffix = match.group(1).count('.'), tag[match.end():]
    return re.compile(re.escape(prefix) + r'(\d+(?:\.\d+){%d})' % parts + re.escape(suffix))


def assess_distance(tag, tags, rules):
    """``(status, latest, why)`` for a pin against a registry's full tag list.

    The list has no dates, and the dated check above only sees recent pushes:
    a pin two majors back still looks young there when the old line keeps
    getting patches. Two things need no dates. A pin ``majors_behind`` majors
    back is behind. A calendar-versioned tag (``2024.1``) carries its own
    date, so it is behind once the newest is ``calver_max_months`` past it.
    """
    shape = _tag_shape(tag)
    have = parse_version(shape.fullmatch(tag).group(1))
    if have[0] >= 10000:
        return OK, '', ''   # a date stamp; every later stamp is just a build
    newer = {}
    for name in tags:
        found = shape.fullmatch(name)
        parsed = parse_version(found.group(1)) if found else None
        # A date-stamped build (20261208.1) next to real versions is no release.
        if parsed and parsed > have and parsed[0] < 10000:
            newer[parsed] = found.group(1)
    if not newer:
        return OK, '', ''
    newest = max(newer)
    latest = newer[newest]
    if have[0] >= 2000 and len(have) >= 2 and len(newest) >= 2:
        months = (newest[0] - have[0]) * 12 + newest[1] - have[1]
        limit = rules.get('calver_max_months', 6)
        if months > limit:
            return BEHIND, latest, f'{latest} is {months} months newer (limit {limit})'
        return OK, latest, ''
    # Count the majors that exist, not the difference: Gitea went from 1.27
    # to 28.0 in one release.
    majors = sorted({k[0] for k in newer if k[0] > have[0]})
    limit = rules.get('majors_behind', 2)
    if len(majors) >= limit:
        lines = ', '.join(str(m) for m in majors[:4]) + (', ...' if len(majors) > 4 else '')
        return BEHIND, latest, (f'{len(majors)} newer majors ({lines}), newest {latest} '
                                f'(limit {limit - 1})')
    return OK, latest, ''


def hub_releases(data, tag):
    """Docker Hub tags shaped like ``tag`` (same prefix, suffix and number of
    version parts), as {version: date pushed}.

    The date is when the tag was last pushed. Images that are rebuilt on a
    schedule re-push every tag, so for those the age reads younger than it is
    and this errs towards "current". The images that matter most are judged
    by vendor support dates instead (the ``products`` map in the policy).
    """
    shape = _tag_shape(tag)
    releases = {}
    for item in data.get('results') or []:
        found = shape.fullmatch(item.get('name') or '')
        if found:
            releases[found.group(1)] = parse_date(
                item.get('tag_last_pushed') or item.get('last_updated'))
    return releases


def check_images(policy, root, fetcher, today):
    """Returns ``(findings, unwatched)``. ``unwatched`` are images this check
    has no way to judge: floating tags and registries it cannot list."""
    rules = policy.get('images') or {}
    products = rules.get('products') or {}
    embedded = rules.get('embedded') or []
    used = collect_images(policy, root)

    jobs, unwatched = [], []   # jobs: (kind, key, image, version, where)
    listed = {}                # image -> (registry, repository, tag, where): full tag lists
    for image, where in sorted(used.items()):
        registry, repository, tag = parse_image(image)
        match = _TAG_VERSION.match(tag)
        version = match.group(1) if match else ''
        product = products.get(f'{registry}/{repository}') or (
            products.get(repository) if registry == 'docker.io' else None)
        watched = False
        for rule in embedded:
            inner = re.search(rule['pattern'], tag)
            if inner:
                jobs.append(('eol', rule['product'], f'{image} ({rule["product"]} {inner.group(1)})',
                             inner.group(1), where))
                watched = True
        if product and version:
            jobs.append(('eol', product, image, version, where))
            continue
        if version and registry in REGISTRIES:
            path = repository
            if registry == 'docker.io' and '/' not in repository:
                path = f'library/{repository}'
            listed[image] = (registry, path, tag, where)
        if version and registry == 'docker.io':
            jobs.append(('hub', listed[image][1], image, tag, where))
        elif version and registry in REGISTRIES:
            pass   # judged by its full tag list alone, below
        elif not watched:
            reason = ('floating tag' if tag in ('', 'latest') else
                      'unrecognized version' if not version else f'{registry} is not listed')
            unwatched.append({'image': image, 'reason': reason, 'where': where})

    def url(kind, key):
        if kind == 'eol':
            return f'https://endoflife.date/api/{key}.json'
        return (f'https://hub.docker.com/v2/repositories/{key}/tags'
                '?page_size=100&ordering=last_updated')

    fetched = fetch_all(fetcher, [url(kind, key) for kind, key, *_ in jobs])
    tag_lists = fetch_tag_lists(fetcher, {(r, p) for r, p, _, _ in listed.values()},
                                rules.get('tag_page_limits') or {})
    findings = []
    for kind, key, image, version, where in jobs:
        data = fetched[url(kind, key)]
        if isinstance(data, FetchError):
            source = 'endoflife.date' if kind == 'eol' else 'Docker Hub'
            finding = Finding('images', image, UNKNOWN, version, why=f'{source}: {data}',
                              where=where)
        elif kind == 'eol':
            status, latest, why = assess_cycle(data, version, today, rules)
            finding = Finding('images', image, status, version, latest, why, where)
        else:
            have = _TAG_VERSION.match(version).group(1)
            status, latest, why, change = assess_releases(
                have, hub_releases(data, version), today,
                rules.get('grace_days', 14), rules.get('major_grace_days', 90))
            finding = Finding('images', image, status, have, latest, why, where, change)
        if kind == 'hub':
            finding = judge_by_tag_list(finding, listed[image], tag_lists, rules)
        hold = find_hold(rules.get('hold'), image)
        findings.append(apply_hold(finding, hold, today, majors_only=False))

    # Registries other than Docker Hub: their full tag list is the only source.
    for image, (registry, path, tag, where) in sorted(listed.items()):
        if registry == 'docker.io':
            continue
        have = _TAG_VERSION.match(tag).group(1)
        finding = judge_by_tag_list(Finding('images', image, OK, have, where=where),
                                    listed[image], tag_lists, rules, alone=True)
        hold = find_hold(rules.get('hold'), image)
        findings.append(apply_hold(finding, hold, today, majors_only=False))
    return findings, unwatched


def fetch_tag_lists(fetcher, keys, page_limits):
    """{(registry, repository): [tags], or the FetchError that stopped it}."""
    if not isinstance(page_limits, dict):
        raise ValueError('images.tag_page_limits must map image repositories to page limits')
    keys = sorted(keys)

    def one(key):
        try:
            return fetcher.tags(*key, page_limit=page_limits.get('/'.join(key), 100))
        except FetchError as exc:
            return exc

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return dict(zip(keys, pool.map(one, keys)))


def judge_by_tag_list(finding, entry, tag_lists, rules, alone=False):
    """Fold the full-tag-list verdict into a finding. It can only make a
    finding worse: the list has no dates, so it never vouches for a pin the
    dated check could not judge. ``alone`` is for images that have no other
    source, where a list that did not load means "unknown"."""
    registry, path, tag, _ = entry
    tags = tag_lists.get((registry, path))
    if isinstance(tags, FetchError) or tags is None:
        if alone:
            finding.status, finding.why = UNKNOWN, f'{registry}: {tags or "no tag list"}'
        return finding
    status, latest, why = assess_distance(tag, tags, rules)
    if status == BEHIND and finding.status != BEHIND:
        finding.status, finding.latest, finding.why, finding.kind = BEHIND, latest, why, 'major'
    elif alone and tag not in tags:
        finding.status, finding.why = UNKNOWN, f'{registry}: pinned tag absent from registry list'
    elif alone:
        finding.latest = latest or finding.have
    return finding


# ---- shipping -------------------------------------------------------------

def check_releases(policy, fetcher, today):
    rules = policy.get('releases') or {}
    repo, release, working = policy['repository'], policy['release_branch'], policy['working_branch']
    api = f'https://api.github.com/repos/{repo}'
    runs_url = (f'{api}/actions/workflows/{rules.get("workflow", "release.yml")}/runs'
                f'?branch={release}&status=completed&per_page=1')
    compare_url = f'{api}/compare/{release}...{working}?per_page=250'
    fetched = fetch_all(fetcher, [runs_url, compare_url])
    findings = []

    runs = fetched[runs_url]
    if isinstance(runs, FetchError):
        findings.append(Finding('releases', 'release workflow', UNKNOWN, why=f'GitHub: {runs}'))
    elif not runs.get('workflow_runs'):
        findings.append(Finding('releases', 'release workflow', UNKNOWN, why='no completed runs'))
    else:
        run = runs['workflow_runs'][0]
        ok = run.get('conclusion') == 'success'
        findings.append(Finding(
            'releases', 'release workflow', OK if ok else BEHIND,
            have=str(run.get('conclusion')),
            why='' if ok else (f'the last release run on {release} ended '
                               f'"{run.get("conclusion")}" on {str(run.get("created_at"))[:10]}, '
                               f'so nothing shipped: {run.get("html_url")}')))

    compare = fetched[compare_url]
    if isinstance(compare, FetchError):
        findings.append(Finding('releases', 'unreleased work', UNKNOWN, why=f'GitHub: {compare}'))
    else:
        # Merge commits and the version-bump bot always sit on the working
        # branch after a release; they are not work waiting to ship.
        waiting = [c for c in compare.get('commits') or []
                   if len(c.get('parents') or []) < 2
                   and not (c.get('commit') or {}).get('message', '').startswith('chore: bump version')]
        dates = [parse_date(((c.get('commit') or {}).get('committer') or {}).get('date'))
                 for c in waiting]
        dates = [d for d in dates if d]
        limit = rules.get('max_unreleased_days', 14)
        age = (today - min(dates)).days if dates else 0
        behind = age > limit
        findings.append(Finding(
            'releases', 'unreleased work', BEHIND if behind else OK,
            have=f'{len(waiting)} commits',
            why=(f'{len(waiting)} commits on {working} are not on {release}; the oldest has '
                 f'waited {age} days (limit {limit})') if behind else ''))
    return findings


def check_pulls(policy, fetcher, today):
    rules = policy.get('pull_requests') or {}
    limit = rules.get('dependency_bot_max_age_days', 7)
    url = f'https://api.github.com/repos/{policy["repository"]}/pulls?state=open&per_page=100'
    data = fetch_all(fetcher, [url])[url]
    if isinstance(data, FetchError):
        return [Finding('pulls', 'dependency pull requests', UNKNOWN, why=f'GitHub: {data}')]
    findings = []
    for pull in data:
        login = ((pull.get('user') or {}).get('login') or '').lower()
        if 'dependabot' not in login and 'renovate' not in login:
            continue
        opened = parse_date(pull.get('created_at'))
        age = (today - opened).days if opened else 0
        findings.append(Finding(
            'pulls', f'#{pull.get("number")} {pull.get("title")}',
            BEHIND if age > limit else OK, have=f'open {age} days',
            why=f'open {age} days with no decision (limit {limit})' if age > limit else '',
            where=[str(pull.get('html_url') or '')]))
    return findings or [Finding('pulls', 'dependency pull requests', OK, have='none open')]


# ---- report ---------------------------------------------------------------

def overall(findings):
    statuses = {f.status for f in findings}
    if BEHIND in statuses:
        return 'behind'
    if statuses & {ENDING, UNKNOWN}:
        return 'attention'
    return 'current'


def _where(where, limit=3):
    shown = ', '.join(where[:limit])
    return shown + (f' +{len(where) - limit} more' if len(where) > limit else '')


def _cell(text):
    return str(text).replace('|', '\\|').replace('\n', ' ')


_BEHIND_MARKER = re.compile(r'^<!-- freshness-behind: (\[.*\]) -->$', re.M)


def behind_ids(findings):
    return sorted(f'{f.area}:{f.name}' for f in findings if f.status == BEHIND)


def newly_behind(findings, previous_report):
    """Items behind now that the previous report did not list.

    The report is red most days, so "it is red" stops being news; what earns a
    notification is something that was fine yesterday. With no previous report
    to compare against, everything is new: the first run should say so once.
    """
    match = _BEHIND_MARKER.search(previous_report or '')
    try:
        before = set(json.loads(match.group(1))) if match else set()
    except ValueError:
        before = set()
    return [item for item in behind_ids(findings) if item not in before]


def render_markdown(findings, unwatched, today, new=None, policy_url=None):
    policy_path = 'scripts/freshness-policy.yml'
    count = {status: sum(1 for f in findings if f.status == status)
             for status in (BEHIND, ENDING, HELD, UNKNOWN, OK)}
    status = overall(findings)
    headline = {'behind': 'Behind', 'attention': 'Needs a look', 'current': 'Current'}[status]
    lines = [
        f'<!-- freshness-status: {status} -->',
        # Read back by the next run to tell what is newly behind.
        f'<!-- freshness-behind: {json.dumps(behind_ids(findings))} -->',
        f'# Freshness report: {headline}',
        '',
        f'{today}: {count[BEHIND]} behind, {count[ENDING]} losing support soon, '
        f'{count[HELD]} held, {count[UNKNOWN]} could not be checked, {count[OK]} current.',
        '',
        f'Measured against [`{policy_path}`]({policy_url or policy_path}) '
        'by `scripts/check-freshness.py`. '
        'Change the policy to change what counts as behind.',
    ]
    if new:
        lines += ['', f'**New since the last report ({len(new)}):** '
                      + ', '.join(f'`{item.split(":", 1)[1]}`' for item in new[:20])
                      + (f' and {len(new) - 20} more' if len(new) > 20 else '')]
    sections = (
        (BEHIND, 'Behind', 'Outside the policy. Each row is something to update, or to hold on purpose.'),
        (ENDING, 'Losing vendor support soon', 'Still supported today; plan the move before the date.'),
        (UNKNOWN, 'Could not be checked', 'Not counted as current. Usually a source that did not answer.'),
        (HELD, 'Held', 'Decided, with a date to look again.'),
    )
    for wanted, title, blurb in sections:
        rows = [f for f in findings if f.status == wanted]
        if not rows:
            continue
        lines += ['', f'## {title} ({len(rows)})', '', blurb, '',
                  '| Area | Item | Have | Target | Why | Where |', '|---|---|---|---|---|---|']
        for f in sorted(rows, key=lambda f: (AREAS.index(f.area), f.name.lower())):
            lines.append('| ' + ' | '.join(_cell(c) for c in (
                f.area, f'`{f.name}`', f.have, f.latest, f.why, _where(f.where))) + ' |')
    if unwatched:
        lines += ['', f'## Not watched ({len(unwatched)})', '',
                  'These images use floating tags, unrecognized versions or unsupported registries.', '',
                  '<details><summary>Show the list</summary>', '',
                  '| Image | Reason | Where |', '|---|---|---|']
        for item in unwatched:
            lines.append(f'| `{_cell(item["image"])}` | {item["reason"]} | {_where(item["where"])} |')
        lines += ['', '</details>']
    return '\n'.join(lines) + '\n'


def render_text(findings, unwatched, today):
    count = {status: sum(1 for f in findings if f.status == status)
             for status in (BEHIND, ENDING, HELD, UNKNOWN, OK)}
    lines = [f'Freshness {today}: {overall(findings).upper()} - {count[BEHIND]} behind, '
             f'{count[ENDING]} losing support soon, {count[HELD]} held, '
             f'{count[UNKNOWN]} could not be checked, {count[OK]} current, '
             f'{len(unwatched)} not watched']
    for wanted in (BEHIND, ENDING, UNKNOWN, HELD):
        rows = [f for f in findings if f.status == wanted]
        if rows:
            lines.append(f'\n{wanted.upper()} ({len(rows)})')
        for f in sorted(rows, key=lambda f: (AREAS.index(f.area), f.name.lower())):
            target = f' -> {f.latest}' if f.latest else ''
            lines.append(f'  [{f.area}] {f.name} {f.have}{target}: {f.why}')
    return '\n'.join(lines)


def run(policy, root, fetcher, today, only=AREAS):
    findings, unwatched = [], []
    if 'python' in only:
        findings += check_python(policy, root, fetcher, today)
    if 'npm' in only:
        findings += check_npm(policy, root, fetcher, today)
    if 'images' in only:
        image_findings, unwatched = check_images(policy, root, fetcher, today)
        findings += image_findings
    if 'releases' in only:
        findings += check_releases(policy, fetcher, today)
    if 'pulls' in only:
        findings += check_pulls(policy, fetcher, today)
    return findings, unwatched


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--policy', type=Path, default=DEFAULT_POLICY)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--registry-templates', type=Path,
                        default=os.environ.get('SERVERKIT_TEMPLATES_DIR') or None,
                        help='also check a local registry templates directory (SERVERKIT_TEMPLATES_DIR)')
    parser.add_argument('--only', default=','.join(AREAS),
                        help=f'comma-separated areas ({", ".join(AREAS)})')
    parser.add_argument('--markdown', type=Path, help='write the report as Markdown')
    parser.add_argument('--json', type=Path, help='write the findings as JSON')
    parser.add_argument('--previous', type=Path,
                        help='the last Markdown report, to list what is newly behind')
    parser.add_argument('--today', type=dt.date.fromisoformat, default=dt.date.today(),
                        help=argparse.SUPPRESS)
    parser.add_argument('--exit-zero', action='store_true',
                        help='exit 0 even when something is behind')
    args = parser.parse_args(argv)

    only = tuple(area.strip() for area in args.only.split(',') if area.strip())
    unknown = [area for area in only if area not in AREAS]
    if unknown:
        parser.error(f'unknown area(s): {", ".join(unknown)}')
    policy = yaml.safe_load(args.policy.read_text(encoding='utf-8'))
    if args.registry_templates:
        policy.setdefault('images', {})['registry_templates'] = args.registry_templates.resolve()
    fetcher = Fetcher(token=os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN'))
    try:
        findings, unwatched = run(policy, args.root, fetcher, args.today, only)
    except ValueError as exc:
        parser.error(str(exc))

    previous = ''
    if args.previous and args.previous.is_file():
        previous = args.previous.read_text(encoding='utf-8')
    new = newly_behind(findings, previous)
    if args.markdown:
        # An issue body has no repository to resolve a relative link against.
        policy_url = (f'https://github.com/{policy["repository"]}/blob/'
                      f'{policy["working_branch"]}/scripts/freshness-policy.yml')
        args.markdown.write_text(
            render_markdown(findings, unwatched, args.today, new, policy_url), encoding='utf-8')
    if args.json:
        args.json.write_text(json.dumps({
            'date': str(args.today), 'status': overall(findings),
            'behind': len(behind_ids(findings)), 'new_behind': new,
            'findings': [asdict(f) for f in findings], 'unwatched': unwatched,
        }, indent=2) + '\n', encoding='utf-8')
    print(render_text(findings, unwatched, args.today))
    return 1 if overall(findings) == 'behind' and not args.exit_zero else 0


if __name__ == '__main__':
    sys.exit(main())
