"""scripts/check-freshness.py: the daily "is anything behind?" report.

The check exists because things went stale without anyone deciding they
should (see the script's docstring). A freshness check has one way to be worse
than no check: reading green when it could not look, or crying wolf so often
it gets muted. Most of these tests pin one of those two edges.

No test here touches the network; sources are scripted through a fake fetcher.
"""
import datetime as dt
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location('check_freshness', REPO / 'scripts/check-freshness.py')
fresh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fresh)

TODAY = dt.date(2026, 11, 15)


def days_ago(n):
    return TODAY - dt.timedelta(days=n)


class FakeFetcher:
    """Answers scripted URLs; anything else fails the way a dead source does."""

    def __init__(self, answers=None, tag_lists=None):
        self.answers = answers or {}
        self.tag_lists = tag_lists or {}
        self.asked = []

    def json(self, url):
        self.asked.append(url)
        for prefix, data in self.answers.items():
            if url.startswith(prefix):
                return data
        raise fresh.FetchError('HTTP 503')

    def tags(self, registry, repository, *, page_limit=100):
        key = f'{registry}/{repository}'
        self.asked.append(key)
        if key in self.tag_lists:
            return self.tag_lists[key]
        raise fresh.FetchError('HTTP 503')


POLICY = {
    'repository': 'acme/panel', 'release_branch': 'main', 'working_branch': 'dev',
    'packages': {'grace_days': 14, 'major_grace_days': 60, 'hold': [
        {'name': 'react', 'also': ['react-dom'], 'reason': 'extensions first',
         'review_by': dt.date(2027, 2, 15)}]},
    'images': {'templates': 'templates', 'dockerfiles': ['Dockerfile'],
               'eol_warning_days': 120, 'grace_days': 14, 'major_grace_days': 90,
               'majors_behind': 2, 'calver_max_months': 6,
               'products': {'mysql': 'mysql', 'mongo': 'mongodb'},
               'embedded': [{'pattern': r'php(\d+\.\d+)', 'product': 'php'}], 'hold': []},
    'releases': {'workflow': 'release.yml', 'max_unreleased_days': 14},
    'pull_requests': {'dependency_bot_max_age_days': 7},
}


class TestVersions:
    @pytest.mark.parametrize('text,expected', [
        ('1.2.3', (1, 2, 3)), ('v2.0', (2, 0)), ('16', (16,)),
        ('2.0.0rc1', None), ('1.0.0-beta.2', None), ('latest', None), ('', None),
    ])
    def test_only_plain_releases_are_versions(self, text, expected):
        assert fresh.parse_version(text) == expected


class TestAssessReleases:
    def assess(self, current, releases):
        return fresh.assess_releases(current, releases, TODAY, 14, 60)

    def test_nothing_newer_is_current(self):
        assert self.assess('2.1.0', {'2.0.9': days_ago(300), '2.1.0': days_ago(40)})[0] == fresh.OK

    def test_a_fresh_release_is_inside_the_grace_period(self):
        status, latest, why, _ = self.assess('2.1.0', {'2.1.1': days_ago(3)})
        assert status == fresh.OK and latest == '2.1.1' and 'grace' in why

    def test_the_clock_starts_at_the_oldest_newer_release(self):
        # Three patches in a month must not keep resetting the deadline.
        status, latest, why, kind = self.assess(
            '2.1.0', {'2.1.1': days_ago(30), '2.1.2': days_ago(9), '2.1.3': days_ago(1)})
        assert (status, latest, kind) == (fresh.BEHIND, '2.1.3', 'update')
        assert '30 days' in why

    def test_a_new_major_gets_its_own_longer_grace(self):
        assert self.assess('2.1.0', {'3.0.0': days_ago(45)})[0] == fresh.OK
        status, latest, why, kind = self.assess('2.1.0', {'3.0.0': days_ago(90), '3.1.0': days_ago(5)})
        assert (status, latest, kind) == (fresh.BEHIND, '3.1.0', 'major')
        assert 'new major' in why and '90 days' in why

    def test_previews_are_never_a_target(self):
        assert self.assess('2.1.0', {'3.0.0rc1': days_ago(200), '2.2.0-beta': days_ago(200)})[0] == fresh.OK

    def test_a_release_without_a_date_is_not_assumed_fresh(self):
        assert self.assess('2.1.0', {'2.1.1': None})[0] == fresh.UNKNOWN

    def test_an_unreadable_pin_is_unknown(self):
        assert self.assess('main', {'2.1.1': days_ago(100)})[0] == fresh.UNKNOWN

    def test_date_stamped_tags_are_newer_builds_not_majors(self):
        status, _, why, kind = self.assess('231128', {'240420': days_ago(500)})
        assert (status, kind) == (fresh.BEHIND, 'update') and 'major' not in why


class TestHolds:
    def finding(self, kind='major'):
        return fresh.Finding('npm', 'react', fresh.BEHIND, '18.3.1', '19.3.1', 'old', kind=kind)

    def test_a_hold_covers_the_major_until_its_review_date(self):
        hold = fresh.find_hold(POLICY['packages']['hold'], 'react-dom')
        held = fresh.apply_hold(self.finding(), hold, TODAY)
        assert held.status == fresh.HELD and 'extensions first' in held.why and '2027-02-15' in held.why

    def test_an_expired_hold_is_behind_again(self):
        hold = {'name': 'react', 'reason': 'later', 'review_by': dt.date(2026, 11, 1)}
        expired = fresh.apply_hold(self.finding(), hold, TODAY)
        assert expired.status == fresh.BEHIND and 'hold expired 2026-11-01' in expired.why

    def test_a_hold_on_the_major_does_not_excuse_a_missed_patch(self):
        hold = fresh.find_hold(POLICY['packages']['hold'], 'react')
        assert fresh.apply_hold(self.finding(kind='update'), hold, TODAY).status == fresh.BEHIND

    def test_every_hold_in_the_real_policy_says_why_and_until_when(self):
        policy = yaml.safe_load((REPO / 'scripts/freshness-policy.yml').read_text(encoding='utf-8'))
        holds = policy['packages']['hold'] + policy['images']['hold']
        assert holds, 'the React and ESLint holds live here'
        for hold in holds:
            assert hold.get('name') and hold.get('reason'), hold
            assert isinstance(hold.get('review_by'), dt.date), hold


class TestPackages:
    def test_requirements_keeps_exact_pins_only(self, tmp_path):
        path = tmp_path / 'requirements.txt'
        path.write_text(
            '# comment\nFlask==3.1.0\nprompture[openai,anthropic]==1.17.0\n'
            "tomli>=2.5.0; python_version < '3.11'\ntzlocal>=5.4.5\n"
            'psutil==7.2.2  # pinned\n', encoding='utf-8')
        assert fresh.read_requirements(path) == {
            'Flask': '3.1.0', 'prompture': '1.17.0', 'psutil': '7.2.2'}

    def test_pypi_skips_yanked_releases(self):
        data = {'releases': {
            '1.0.1': [{'upload_time_iso_8601': '2026-01-05T10:00:00Z', 'yanked': False}],
            '1.0.2': [{'upload_time_iso_8601': '2026-02-05T10:00:00Z', 'yanked': True}],
            '1.0.3': []}}
        assert fresh.pypi_releases(data) == {'1.0.1': dt.date(2026, 1, 5)}

    def test_npm_stops_at_the_latest_dist_tag(self):
        data = {'dist-tags': {'latest': '2.1.0', 'next': '3.0.0'},
                'time': {'created': '2020-01-01T00:00:00Z', '2.1.0': '2026-01-05T00:00:00Z',
                         '3.0.0': '2026-03-01T00:00:00Z', '2.2.0-rc.1': '2026-02-01T00:00:00Z'}}
        assert fresh.npm_releases(data) == {'2.1.0': dt.date(2026, 1, 5)}

    def test_python_check_reports_behind_current_and_unreachable(self, tmp_path):
        (tmp_path / 'backend').mkdir()
        (tmp_path / 'backend/requirements.txt').write_text(
            'old==1.0.0\nfine==2.0.0\ngone==3.0.0\n', encoding='utf-8')
        release = lambda day: [{'upload_time_iso_8601': f'{day}T00:00:00Z', 'yanked': False}]
        fetcher = FakeFetcher({
            'https://pypi.org/pypi/old/json': {'releases': {
                '1.0.0': release('2025-01-01'), '1.0.1': release(str(days_ago(40)))}},
            'https://pypi.org/pypi/fine/json': {'releases': {'2.0.0': release('2026-10-01')}},
        })
        by_name = {f.name: f for f in fresh.check_python(POLICY, tmp_path, fetcher, TODAY)}
        assert by_name['old'].status == fresh.BEHIND and by_name['old'].latest == '1.0.1'
        assert by_name['fine'].status == fresh.OK
        # A source that did not answer is never reported as current.
        assert by_name['gone'].status == fresh.UNKNOWN and '503' in by_name['gone'].why

    def test_npm_check_reads_what_the_lockfile_installed(self, tmp_path):
        (tmp_path / 'frontend').mkdir()
        (tmp_path / 'frontend/package.json').write_text(json.dumps({
            'dependencies': {'react': '^18.3.1'}, 'devDependencies': {'vite': '^8.3.5'}}))
        (tmp_path / 'frontend/package-lock.json').write_text(json.dumps({'packages': {
            'node_modules/react': {'version': '18.3.1'}, 'node_modules/vite': {'version': '8.3.8'}}}))
        fetcher = FakeFetcher({
            'https://registry.npmjs.org/react': {
                'dist-tags': {'latest': '19.3.1'},
                'time': {'18.3.1': '2024-04-26T00:00:00Z', '19.0.0': '2024-12-05T00:00:00Z',
                         '19.3.1': '2026-09-01T00:00:00Z'}},
            'https://registry.npmjs.org/vite': {
                'dist-tags': {'latest': '8.3.8'}, 'time': {'8.3.8': '2026-11-01T00:00:00Z'}},
        })
        by_name = {f.name: f for f in fresh.check_npm(POLICY, tmp_path, fetcher, TODAY)}
        assert by_name['react'].status == fresh.HELD and by_name['react'].have == '18.3.1'
        assert by_name['vite'].status == fresh.OK


class TestImages:
    def test_policy_covers_tracked_dockerfiles_and_generated_proxy_images(self):
        policy = yaml.safe_load(fresh.DEFAULT_POLICY.read_text(encoding='utf-8'))
        rules = policy['images']
        if (REPO / '.git').exists():
            tracked = subprocess.check_output(
                ['git', 'ls-files', '-z', '--', '*Dockerfile*'], cwd=REPO,
                text=True, timeout=15,
            ).split('\0')
            assert set(filter(None, tracked)) <= set(rules['dockerfiles'])
        assert 'frontend/Dockerfile' in rules['dockerfiles']
        assert 'backend/app/services/proxy_stack_service.py' in rules['sources']
        assert not fresh.find_hold(rules['hold'], 'postgres:12-alpine')
        assert fresh.find_hold(rules['hold'], 'clickhouse/clickhouse-server:25.12.5-alpine')

    def test_nested_dockerfiles_and_literal_image_constants(self, tmp_path):
        (tmp_path / 'frontend').mkdir()
        (tmp_path / 'frontend/Dockerfile').write_text('FROM node:22-alpine\n')
        (tmp_path / 'proxy.py').write_text(
            'raise AssertionError("never import this module")\n'
            'class Proxy:\n'
            '    TRAEFIK_IMAGE = "traefik:v3.7"\n'
            '    CADDY_IMAGE: str = "caddy:2.11-alpine"\n'
            '    FALLBACK_IMAGE = get_dynamic_image()\n'
            '    # OLD_IMAGE = "traefik:v1"\n',
            encoding='utf-8')
        policy = {'images': {'dockerfiles': ['frontend/Dockerfile'], 'sources': ['proxy.py']}}
        assert fresh.collect_images(policy, tmp_path) == {
            'node:22-alpine': ['frontend/Dockerfile'],
            'traefik:v3.7': ['proxy.py'],
            'caddy:2.11-alpine': ['proxy.py'],
        }

    def test_combined_report_preserves_both_catalog_origins_and_paused_pins(
            self, tmp_path, monkeypatch):
        panel, registry = tmp_path / 'panel', tmp_path / 'registry/templates'
        bundle = panel / 'templates'
        for directory in (bundle, registry):
            directory.mkdir(parents=True)
            (directory / 'posthog.yaml').write_text(yaml.safe_dump({
                'installable': False, 'compose': {'services': {'db': {'image': 'mysql:8.0'}}}}))
        (registry / 'extra.yml').write_text(yaml.safe_dump({'compose': {'services': {
            'store': {'image': 'minio/minio:RELEASE.2025-04-22T22-12-26Z'}}}}))
        policy_path = panel / 'policy.yml'
        policy_path.write_text(yaml.safe_dump(POLICY))
        fetcher = FakeFetcher({'https://endoflife.date/api/mysql.json': self.CYCLES})
        monkeypatch.setattr(fresh, 'Fetcher', lambda token=None: fetcher)
        output = tmp_path / 'report.json'
        args = ['--root', str(panel), '--only', 'images', '--policy', str(policy_path),
                '--registry-templates', str(registry), '--json', str(output), '--today', str(TODAY)]
        assert fresh.main(args) == 1
        report = json.loads(output.read_text(encoding='utf-8'))
        assert len(report['findings']) == 1 and report['findings'][0]['status'] == fresh.BEHIND
        assert report['findings'][0]['where'] == [
            'bundle/posthog (paused)', 'registry/posthog (paused)']
        assert report['unwatched'][0]['reason'] == 'unrecognized version'
        assert report['unwatched'][0]['where'] == ['registry/extra']
        assert len(fetcher.asked) == 1

    def test_an_explicit_missing_registry_is_not_reported_current(self, tmp_path):
        (tmp_path / 'templates').mkdir()
        (tmp_path / 'templates/app.yaml').write_text('compose: {}\n')
        policy = {'images': {'templates': 'templates', 'registry_templates': 'missing'}}
        with pytest.raises(ValueError, match='No template YAML'):
            fresh.collect_images(policy, tmp_path)

    @pytest.mark.parametrize('reference,expected', [
        ('mysql:8.4', ('docker.io', 'mysql', '8.4')),
        ('library/redis:7-alpine', ('docker.io', 'redis', '7-alpine')),
        ('grafana/grafana:10.2.0', ('docker.io', 'grafana/grafana', '10.2.0')),
        ('ghcr.io/org/app:v1.2@sha256:abc', ('ghcr.io', 'org/app', 'v1.2')),
        ('localhost:5000/app', ('localhost:5000', 'app', '')),
        ('nginx', ('docker.io', 'nginx', '')),
    ])
    def test_image_references_split_into_registry_repository_tag(self, reference, expected):
        assert fresh.parse_image(reference) == expected

    def test_dockerfile_bases_skip_platform_flags_and_own_stages(self):
        text = ('FROM --platform=$BUILDPLATFORM node:22-alpine AS build\n'
                'RUN true\nFROM python:3.11-slim AS runtime\nFROM runtime\nFROM scratch\n')
        assert fresh.dockerfile_bases(text) == ['node:22-alpine', 'python:3.11-slim']

    def test_template_images_resolve_defaults_and_read_built_images_from_their_dockerfile(self):
        template = {
            'variables': [{'name': 'VERSION', 'default': '7.1.3-php8.3-apache'}],
            'compose': {'services': {
                'wordpress': {'image': 'serverkit-wp-runtime:${APP_NAME}'},
                'db': {'image': 'mysql:8.4'},
                'cache': {'image': 'redis:${REDIS_TAG:-7-alpine}'}}},
            'files': [{'path': 'Dockerfile', 'content': 'FROM wordpress:${VERSION}\nRUN true\n'}],
        }
        # The locally built image has no tag to judge; its FROM line does.
        assert fresh.template_images(template) == [
            'mysql:8.4', 'redis:7-alpine', 'wordpress:7.1.3-php8.3-apache']

    def test_images_in_a_stack_written_out_by_code_are_collected(self, tmp_path):
        # A compose stack built from a string in a service module pins images
        # no template lists; it went out of support unseen for that reason.
        source = tmp_path / 'stack_service.py'
        source.write_text(
            'COMPOSE = """services:\n'
            '  web:\n    image: wordpress:latest\n'
            '  db:\n    image: "mysql:8.4"  # pinned\n'
            '  job:\n    image: {registry}/job:{tag}\n'
            '  app:\n    image: ${APP_IMAGE}\n"""\n', encoding='utf-8')
        assert fresh.embedded_images(source.read_text(encoding='utf-8')) == [
            'wordpress:latest', 'mysql:8.4']
        (tmp_path / 'templates').mkdir()
        policy = {'images': {'templates': 'templates', 'sources': ['stack_service.py', 'gone.py']}}
        assert fresh.collect_images(policy, tmp_path) == {
            'mysql:8.4': ['stack_service.py'], 'wordpress:latest': ['stack_service.py']}

    CYCLES = [
        {'cycle': '9.7', 'lts': True, 'eol': '2034-04-30', 'latest': '9.7.4',
         'latestReleaseDate': str(days_ago(26))},
        {'cycle': '8.4', 'lts': True, 'eol': '2032-04-30', 'latest': '8.4.9',
         'latestReleaseDate': str(days_ago(26))},
        {'cycle': '8.0', 'eol': '2026-04-30', 'latest': '8.0.46', 'latestReleaseDate': '2026-04-21'},
    ]

    def cycle(self, version, cycles=None):
        return fresh.assess_cycle(cycles or self.CYCLES, version, TODAY, POLICY['images'])

    def test_a_line_past_vendor_support_is_behind_and_names_where_to_go(self):
        status, target, why = self.cycle('8.0')
        assert status == fresh.BEHIND and target == '9.7 (LTS)' and 'ended on 2026-04-30' in why

    def test_a_supported_line_is_current(self):
        assert self.cycle('8.4')[0] == fresh.OK

    def test_support_ending_soon_is_flagged_before_the_date(self):
        cycles = [{'cycle': '5.0', 'eol': str(TODAY + dt.timedelta(days=60)), 'latest': '5.0.1'}]
        status, _, why = self.cycle('5.0', cycles)
        assert status == fresh.ENDING and 'in 60 days' in why

    def test_a_fully_pinned_tag_must_keep_up_with_its_lines_patches(self):
        status, target, why = self.cycle('8.4.3')
        assert (status, target) == (fresh.BEHIND, '8.4.9') and '26 days' in why
        # A minor pin floats across patches, so there is nothing to trail.
        assert self.cycle('8.4')[0] == fresh.OK

    def test_a_major_only_tag_is_judged_by_the_line_with_support_left(self):
        cycles = [
            {'cycle': '7.3', 'eol': '2024-10-02', 'latest': '7.3.4'},
            {'cycle': '7.0', 'eol': '2027-08-31', 'latest': '7.0.30'},
        ]
        # `mongo:7` must not be condemned for a short-lived 7.3.
        assert self.cycle('7', cycles)[0] == fresh.OK
        ended = [{'cycle': '6.2', 'eol': '2024-01-01'}, {'cycle': '6.0', 'eol': '2025-07-31'}]
        assert self.cycle('6', ended)[0] == fresh.BEHIND

    def test_older_than_everything_listed_is_behind_not_unknown(self):
        cycles = [{'cycle': '26.8', 'lts': True, 'eol': False}, {'cycle': '25.5', 'eol': '2025-08-29'}]
        status, target, why = self.cycle('23.3', cycles)
        assert status == fresh.BEHIND and target == '26.8 (LTS)' and 'older than every' in why
        assert self.cycle('25.9', cycles)[0] == fresh.UNKNOWN

    def test_hub_tags_must_match_the_pins_shape(self):
        data = {'results': [
            {'name': 'v1.4.3', 'tag_last_pushed': '2026-05-15T00:00:00Z'},
            {'name': 'v1.4', 'tag_last_pushed': '2026-05-15T00:00:00Z'},
            {'name': '1.4.3', 'tag_last_pushed': '2026-05-15T00:00:00Z'},
            {'name': 'v1.5.0-rc1', 'tag_last_pushed': '2026-06-01T00:00:00Z'},
            {'name': 'v1.3.0', 'tag_last_pushed': '2026-01-01T00:00:00Z'}]}
        assert fresh.hub_releases(data, 'v1.3.0') == {
            '1.4.3': dt.date(2026, 5, 15), '1.3.0': dt.date(2026, 1, 1)}
        alpine = {'results': [{'name': '7.2.15-alpine', 'tag_last_pushed': '2026-10-27T00:00:00Z'},
                              {'name': '7.2.15', 'tag_last_pushed': '2026-10-27T00:00:00Z'}]}
        assert fresh.hub_releases(alpine, '7.2.11-alpine') == {'7.2.15': dt.date(2026, 10, 27)}

    def test_image_check_end_to_end(self, tmp_path):
        (tmp_path / 'templates').mkdir()
        (tmp_path / 'Dockerfile').write_text('FROM python:3.11-slim\n', encoding='utf-8')
        (tmp_path / 'templates/blog.yaml').write_text(yaml.safe_dump({
            'variables': [{'name': 'VERSION', 'default': '7.1.3-php8.3-apache'}],
            'compose': {'services': {
                'db': {'image': 'mysql:8.0'},
                'app': {'image': 'acme/app:v1.3.0'},
                'side': {'image': 'ghcr.io/acme/side:2.0'},
                'tool': {'image': 'acme/tool:latest'}}},
            'files': [{'path': 'Dockerfile', 'content': 'FROM wordpress:${VERSION}\n'}],
        }), encoding='utf-8')
        (tmp_path / 'templates/shop.yaml').write_text(yaml.safe_dump({
            'compose': {'services': {'db': {'image': 'mysql:8.0'}}}}), encoding='utf-8')
        fetcher = FakeFetcher({
            'https://endoflife.date/api/mysql.json': self.CYCLES,
            'https://endoflife.date/api/php.json': [{'cycle': '8.3', 'eol': '2027-12-31',
                                                      'latest': '8.3.36'}],
            'https://hub.docker.com/v2/repositories/acme/app/tags': {'results': [
                {'name': 'v1.4.0', 'tag_last_pushed': f'{days_ago(100)}T00:00:00Z'}]},
        })
        findings, unwatched = fresh.check_images(POLICY, tmp_path, fetcher, TODAY)
        by_name = {f.name: f for f in findings}

        mysql = by_name['mysql:8.0']
        assert mysql.status == fresh.BEHIND and mysql.where == ['blog', 'shop']
        assert by_name['acme/app:v1.3.0'].status == fresh.BEHIND
        assert by_name['wordpress:7.1.3-php8.3-apache (php 8.3)'].status == fresh.OK
        # Docker Hub did not answer for these: unknown, never current.
        assert by_name['python:3.11-slim'].status == fresh.UNKNOWN
        assert by_name['wordpress:7.1.3-php8.3-apache'].status == fresh.UNKNOWN
        # ghcr.io is read from its tag list; that did not answer either.
        assert by_name['ghcr.io/acme/side:2.0'].status == fresh.UNKNOWN
        assert {(u['image'], u['reason']) for u in unwatched} == {('acme/tool:latest', 'floating tag')}
        # One request per source, however many templates share an image.
        assert sum(1 for url in fetcher.asked if 'mysql.json' in url) == 1


class TestTagLists:
    RULES = POLICY['images']

    def distance(self, tag, tags):
        return fresh.assess_distance(tag, tags, self.RULES)

    def test_two_majors_behind_is_behind_without_any_dates(self):
        tags = ['1.22.0', '1.123.0', '2.0.0', '2.11.3', '3.5.6', '3.6.0-beta', '3.5', 'stable']
        status, latest, why = self.distance('1.22.0', tags)
        assert (status, latest) == (fresh.BEHIND, '3.5.6') and '2 newer majors (2, 3)' in why

    def test_one_major_behind_is_left_to_the_dated_check(self):
        assert self.distance('2.11.3', ['2.11.3', '3.5.6'])[0] == fresh.OK
        assert self.distance('3.5.6', ['3.5.6', '1.0.0']) == (fresh.OK, '', '')

    def test_majors_are_counted_not_subtracted(self):
        # Gitea went from 1.27 to 28.0 in one release.
        assert self.distance('1.27', ['1.26', '1.27', '28.0', '28.4'])[0] == fresh.OK

    def test_date_stamped_builds_are_not_majors(self):
        status, latest, _ = self.distance('13', ['13', '14', '15', '20261208'])
        assert (status, latest) == (fresh.BEHIND, '15')
        assert self.distance('13', ['13', '14', '20261208'])[0] == fresh.OK

    def test_only_tags_of_the_same_shape_count(self):
        tags = ['9.0', '10.1', '8.0-alpine', '7.4-alpine', 'v10.0-alpine']
        assert self.distance('7.2-alpine', tags) == (fresh.OK, '8.0', '')

    def test_calendar_versions_are_judged_by_the_date_they_carry(self):
        tags = ['2024.1', '2026.11', '2026.12', '2026.12.2', '2026.12.0b1']
        status, latest, why = self.distance('2024.1', tags)
        assert (status, latest) == (fresh.BEHIND, '2026.12') and '35 months newer' in why
        assert self.distance('2026.8', tags)[0] == fresh.OK

    def test_fetcher_follows_registry_pagination_with_a_pull_token(self):
        pages = {
            'https://ghcr.io/token?scope=repository:org/app:pull': ({'token': 't'}, None),
            'https://ghcr.io/v2/org/app/tags/list?n=1000': (
                {'tags': ['1.0']}, '</v2/org/app/tags/list?last=1.0&n=1000>; rel="next"'),
            'https://ghcr.io/v2/org/app/tags/list?last=1.0&n=1000': ({'tags': ['2.0']}, None),
        }

        class Scripted(fresh.Fetcher):
            def _get(self, url, extra_headers):
                if '/tags/list' in url:
                    assert extra_headers == {'Authorization': 'Bearer t'}
                return pages[url]

        assert Scripted().tags('ghcr.io', 'org/app') == ['1.0', '2.0']

    def test_page_limit_is_scoped_and_requires_complete_evidence(self, tmp_path):
        names = ['immich-app/immich-machine-learning', 'org/ordinary']
        (tmp_path / 'templates').mkdir()
        services = {str(i): {'image': f'ghcr.io/{name}:v3.4.1'} for i, name in enumerate(names)}
        (tmp_path / 'templates/large.yaml').write_text(
            yaml.safe_dump({'compose': {'services': services}}), encoding='utf-8')

        class ManyPages(fresh.Fetcher):
            def json(self, url):
                return {'token': 't'}

            def _get(self, url, extra_headers):
                endpoint, _, query = url.partition('?')
                number = 1 if query == 'n=1000' else int(query.split('=')[-1])
                if number == 237:
                    return {'tags': ['v4.0.0', 'v5.0.0']}, None
                tag = 'v3.4.1' if number == 1 else f'commit-{number}'
                return {'tags': [tag]}, f'<{endpoint}?page={number + 1}>; rel="next"'

        limits = yaml.safe_load(fresh.DEFAULT_POLICY.read_text(encoding='utf-8'))['images']['tag_page_limits']
        policy = {'images': {'templates': 'templates', 'tag_page_limits': limits}}
        findings, _ = fresh.check_images(policy, tmp_path, ManyPages(), TODAY)
        by_name = {item.name: item for item in findings}
        large = by_name[f'ghcr.io/{names[0]}:v3.4.1']
        ordinary = by_name[f'ghcr.io/{names[1]}:v3.4.1']
        assert (large.status, large.latest) == (fresh.BEHIND, '5.0.0')
        assert ordinary.status == fresh.UNKNOWN and '100 pages' in ordinary.why

    def test_registry_only_pin_must_exist_before_reporting_current(self):
        finding = fresh.Finding('images', 'ghcr.io/org/app:v3.4.1', fresh.OK, '3.4.1')
        entry = ('ghcr.io', 'org/app', 'v3.4.1', [])
        lists = {('ghcr.io', 'org/app'): ['v3.4.0', 'commit-abc']}
        result = fresh.judge_by_tag_list(finding, entry, lists, {}, alone=True)
        assert result.status == fresh.UNKNOWN and 'absent' in result.why

    def test_unexpected_pagination_and_empty_lists_fail_closed(self):
        class Scripted(fresh.Fetcher):
            def _get(self, url, extra_headers):
                if '/token?' in url:
                    return {'token': 't'}, None
                assert url.startswith('https://ghcr.io/')
                return self.page

        fetcher = Scripted()
        fetcher.page = ({'tags': ['1.0']}, '<?n=1000>; rel="next"')
        with pytest.raises(fresh.FetchError, match='repeated registry pagination link'):
            fetcher.tags('ghcr.io', 'org/app')
        for limit in (0, 501, True, 'invalid'):
            with pytest.raises(fresh.FetchError, match='page limit'):
                fetcher.tags('ghcr.io', 'org/app', page_limit=limit)
        with pytest.raises(ValueError, match='tag_page_limits'):
            fresh.fetch_tag_lists(fetcher, [], ['org/app'])
        for page in [({'tags': ['1.0']}, '<https://example.org/next>; rel="next"'),
                     ({'tags': []}, None), ({'tags': None}, None)]:
            fetcher.page = page
            with pytest.raises(fresh.FetchError):
                fetcher.tags('ghcr.io', 'org/app')

    def test_full_tag_lists_catch_what_recent_pushes_hide(self, tmp_path):
        (tmp_path / 'templates').mkdir()
        (tmp_path / 'templates/flows.yaml').write_text(yaml.safe_dump({'compose': {'services': {
            'app': {'image': 'acme/flows:1.22.0'},
            'home': {'image': 'ghcr.io/acme/home:2024.1'},
            'gone': {'image': 'ghcr.io/acme/gone:2.0'},
            'far': {'image': 'quay.io/acme/far:1.0'}}}}), encoding='utf-8')
        fetcher = FakeFetcher({
            # Docker Hub's recent page holds only fresh 3.x pushes, so the dated
            # check finds nothing older than its grace period.
            'https://hub.docker.com/v2/repositories/acme/flows/tags': {'results': [
                {'name': '3.5.6', 'tag_last_pushed': f'{days_ago(5)}T00:00:00Z'}]},
        }, tag_lists={
            'docker.io/acme/flows': ['1.22.0', '2.0.0', '3.5.6'],
            'ghcr.io/acme/home': ['2024.1', '2026.10'],
        })
        findings, unwatched = fresh.check_images(POLICY, tmp_path, fetcher, TODAY)
        by_name = {f.name: f for f in findings}

        flows = by_name['acme/flows:1.22.0']
        assert (flows.status, flows.latest, flows.kind) == (fresh.BEHIND, '3.5.6', 'major')
        assert by_name['ghcr.io/acme/home:2024.1'].status == fresh.BEHIND
        # No other source for it, so a list that did not load is unknown.
        assert by_name['ghcr.io/acme/gone:2.0'].status == fresh.UNKNOWN
        assert [u['image'] for u in unwatched] == ['quay.io/acme/far:1.0']

    def test_a_hold_covers_a_tag_list_verdict(self, tmp_path):
        (tmp_path / 'templates').mkdir()
        (tmp_path / 'templates/home.yaml').write_text(yaml.safe_dump({'compose': {'services': {
            'home': {'image': 'ghcr.io/acme/home:2024.1'}}}}), encoding='utf-8')
        policy = {**POLICY, 'images': {**POLICY['images'], 'hold': [
            {'name': 'ghcr.io/acme/home:2024.1', 'reason': 'waits on a migration',
             'review_by': dt.date(2027, 1, 1)}]}}
        fetcher = FakeFetcher(tag_lists={'ghcr.io/acme/home': ['2024.1', '2026.10']})
        findings, _ = fresh.check_images(policy, tmp_path, fetcher, TODAY)
        assert [f.status for f in findings] == [fresh.HELD]


class TestShipping:
    API = 'https://api.github.com/repos/acme/panel'

    def commit(self, message, day, parents=1):
        return {'parents': [{}] * parents,
                'commit': {'message': message, 'committer': {'date': f'{day}T00:00:00Z'}}}

    def fetcher(self, conclusion='success', commits=()):
        return FakeFetcher({
            f'{self.API}/actions/workflows/release.yml/runs': {'workflow_runs': [{
                'conclusion': conclusion, 'created_at': '2026-11-15T02:59:12Z',
                'html_url': 'https://github.com/acme/panel/actions/runs/1'}]},
            f'{self.API}/compare/main...dev': {'commits': list(commits)},
        })

    def test_a_failed_release_run_is_behind_and_links_the_run(self):
        # The release before this check existed failed and nothing shipped;
        # nobody noticed until the next one.
        by_name = {f.name: f for f in fresh.check_releases(POLICY, self.fetcher('failure'), TODAY)}
        run = by_name['release workflow']
        assert run.status == fresh.BEHIND and 'nothing shipped' in run.why and '/runs/1' in run.why

    def test_bookkeeping_commits_are_not_unreleased_work(self):
        commits = [self.commit('chore: bump version to 1.11.43 [skip ci]', days_ago(40)),
                   self.commit('Merge main into dev', days_ago(40), parents=2)]
        by_name = {f.name: f for f in fresh.check_releases(POLICY, self.fetcher(commits=commits), TODAY)}
        assert by_name['release workflow'].status == fresh.OK
        assert by_name['unreleased work'].status == fresh.OK

    def test_real_work_waiting_too_long_is_behind(self):
        commits = [self.commit('Fix the thing', days_ago(20)), self.commit('Add a thing', days_ago(2))]
        work = {f.name: f for f in fresh.check_releases(
            POLICY, self.fetcher(commits=commits), TODAY)}['unreleased work']
        assert work.status == fresh.BEHIND and '2 commits' in work.why and '20 days' in work.why

    def test_unreachable_github_is_unknown(self):
        assert {f.status for f in fresh.check_releases(POLICY, FakeFetcher(), TODAY)} == {fresh.UNKNOWN}

    def test_stale_dependency_pull_requests_are_behind(self):
        pulls = [
            {'number': 215, 'title': 'bump eslint', 'user': {'login': 'dependabot[bot]'},
             'created_at': f'{days_ago(9)}T00:00:00Z', 'html_url': 'https://x/215'},
            {'number': 256, 'title': 'bump backend', 'user': {'login': 'dependabot[bot]'},
             'created_at': f'{days_ago(1)}T00:00:00Z', 'html_url': 'https://x/256'},
            {'number': 300, 'title': 'feature', 'user': {'login': 'someone'},
             'created_at': f'{days_ago(90)}T00:00:00Z', 'html_url': 'https://x/300'},
        ]
        findings = fresh.check_pulls(POLICY, FakeFetcher({f'{self.API}/pulls': pulls}), TODAY)
        assert [(f.name, f.status) for f in findings] == [
            ('#215 bump eslint', fresh.BEHIND), ('#256 bump backend', fresh.OK)]
        assert fresh.check_pulls(POLICY, FakeFetcher({f'{self.API}/pulls': []}), TODAY)[0].status == fresh.OK


class TestReport:
    def findings(self, *statuses):
        return [fresh.Finding('python', f'pkg{i}', status, '1.0', '1.1', 'because | pipe', ['a', 'b', 'c', 'd'])
                for i, status in enumerate(statuses)]

    @pytest.mark.parametrize('statuses,expected', [
        ((fresh.OK, fresh.HELD), 'current'),
        ((fresh.OK, fresh.UNKNOWN), 'attention'),
        ((fresh.ENDING,), 'attention'),
        ((fresh.UNKNOWN, fresh.BEHIND), 'behind'),
    ])
    def test_overall_status(self, statuses, expected):
        assert fresh.overall(self.findings(*statuses)) == expected

    def test_markdown_carries_a_status_marker_and_escapes_cells(self):
        report = fresh.render_markdown(
            self.findings(fresh.BEHIND, fresh.OK, fresh.UNKNOWN),
            [{'image': 'acme/tool:latest', 'reason': 'floating tag', 'where': ['blog']}], TODAY)
        assert report.startswith('<!-- freshness-status: behind -->\n'
                                 '<!-- freshness-behind: ["python:pkg0"] -->\n'
                                 '# Freshness report: Behind')
        assert '1 behind' in report and '1 could not be checked' in report and '1 current' in report
        assert 'because \\| pipe' in report and 'a, b, c +1 more' in report
        assert '## Not watched (1)' in report and '## Held' not in report

    def test_only_what_was_fine_yesterday_is_new(self):
        # The report is red most days; a notification is for what changed.
        yesterday = fresh.render_markdown(self.findings(fresh.BEHIND, fresh.OK), [], TODAY)
        today = self.findings(fresh.BEHIND, fresh.BEHIND)
        assert fresh.newly_behind(today, yesterday) == ['python:pkg1']
        assert fresh.newly_behind(today, fresh.render_markdown(today, [], TODAY)) == []
        # No earlier report (first run, or the issue was edited by hand): say it once.
        assert fresh.newly_behind(today, '') == ['python:pkg0', 'python:pkg1']
        assert fresh.newly_behind(today, '<!-- freshness-behind: [not json -->') == [
            'python:pkg0', 'python:pkg1']
        report = fresh.render_markdown(today, [], TODAY, new=['python:pkg1'])
        assert '**New since the last report (1):** `pkg1`' in report

    def test_exit_code_follows_the_report(self, tmp_path, monkeypatch, capsys):
        (tmp_path / 'backend').mkdir()
        (tmp_path / 'backend/requirements.txt').write_text('old==1.0.0\n', encoding='utf-8')
        answers = {'https://pypi.org/pypi/old/json': {'releases': {'1.0.1': [
            {'upload_time_iso_8601': f'{days_ago(40)}T00:00:00Z', 'yanked': False}]}}}
        monkeypatch.setattr(fresh, 'Fetcher', lambda token=None: FakeFetcher(answers))
        args = ['--root', str(tmp_path), '--only', 'python', '--today', str(TODAY),
                '--json', str(tmp_path / 'out.json'), '--markdown', str(tmp_path / 'out.md')]
        assert fresh.main(args) == 1
        assert fresh.main(args + ['--exit-zero']) == 0
        assert 'BEHIND' in capsys.readouterr().out
        saved = json.loads((tmp_path / 'out.json').read_text(encoding='utf-8'))
        assert saved['status'] == 'behind' and saved['findings'][0]['name'] == 'old'
        assert saved['new_behind'] == ['python:old']
        # Fed its own report back, nothing is new the second time.
        assert fresh.main(args + ['--exit-zero', '--previous', str(tmp_path / 'out.md')]) == 0
        assert json.loads((tmp_path / 'out.json').read_text(encoding='utf-8'))['new_behind'] == []
        assert (tmp_path / 'out.md').read_text(encoding='utf-8').startswith('<!-- freshness-status: behind -->')
