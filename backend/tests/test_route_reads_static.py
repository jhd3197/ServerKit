"""Every read route decides who may see it, proven from the source.

The advisories of late 2026 were almost all one mistake: a GET that asks for a
sign-in and then answers everybody alike. test_route_authz_static.py only looks
at routes that change something, and not at extensions. This file covers both.

Routes that answer every account the same on purpose are in ``open_reads.txt``.
A new route that never asks who is calling fails here until it filters by the
caller, gets a role decorator, or is added to that file by someone who checked
that nothing in the answer belongs to one tenant or to the admin.
"""
import ast
import inspect
from pathlib import Path

from test_route_authz_static import (
    ATTRIBUTE_GATES, AUTHORIZATION_PRIMITIVES, IDENTITY_PRIMITIVES, _called_names,
    _module_functions, _reachable_names,
)
from tracked_files import is_tracked, tracked_py_files

BACKEND = Path(__file__).resolve().parents[1]
OPEN_READS = BACKEND / 'tests' / 'open_reads.txt'
ROLE_DECORATORS = {'admin_required', 'developer_required', 'permission_required',
                   'require_role', 'require_app_member'}
# Checks that live in another module than the route.
SHARED_GATES = {'_get_operable_server', '_get_server_for_secret_read',
                'filter_accessible_servers', 'get_accessible_server'}

# Extension routes without a role check, with what makes that right.
EXTENSION_ROUTES = {
    'status_pages.get_public_page': 'the published status page',
    'status_pages.get_badge': 'the badge of a published status page',
    'status_pages.list_pages': 'names and addresses of status pages, which are made to be published',
    'status_pages.get_page': 'same fields as the list',
    'status_pages.list_incidents': 'incidents of a status page',
    'status_pages.get_history': 'up or down over time, by monitor',
    'ftp.get_status': 'whether an FTP server is installed and running',
}


def _open_reads():
    lines = OPEN_READS.read_text(encoding='utf-8').splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith('#')]


def _reads_that_never_ask(app):
    modules, found = {}, set()
    for rule in app.url_map.iter_rules():
        view = app.view_functions.get(rule.endpoint)
        if 'GET' not in rule.methods or view is None or getattr(view, '_sk_authz', None):
            continue
        plain = inspect.unwrap(view)
        path = inspect.getsourcefile(plain)
        if path is None or '/app/api/' not in path.replace('\\', '/'):
            continue
        if path not in modules:
            modules[path] = _module_functions(path)
        names = _reachable_names(modules[path], plain.__name__)
        if not names & (AUTHORIZATION_PRIMITIVES | ATTRIBUTE_GATES | IDENTITY_PRIMITIVES
                        | SHARED_GATES):
            found.add(rule.endpoint)
    return found


def test_a_new_read_route_asks_who_is_calling(app):
    listed = _open_reads()
    found = _reads_that_never_ask(app)
    assert listed == sorted(set(listed)), 'keep open_reads.txt sorted, one route per line'
    assert not found - set(listed), (
        'These read routes never look at the caller, so every account gets the same answer:\n  '
        + '\n  '.join(sorted(found - set(listed)))
        + '\nFilter by the caller or add a role decorator. Only if the answer holds nothing of '
          'one tenant or of the admin, add the route to tests/open_reads.txt.')
    assert not set(listed) - found, (
        f'No longer open, remove from open_reads.txt: {sorted(set(listed) - found)}')


def _decorators(function):
    for node in function.decorator_list:
        target = node.func if isinstance(node, ast.Call) else node
        yield (target.attr if isinstance(target, ast.Attribute) else target.id), target


def _extension_sources():
    tracked = tracked_py_files(str(BACKEND))
    yield from sorted((BACKEND.parent / 'builtin-extensions').glob('*/backend/*.py'))
    for path in sorted((BACKEND / 'app' / 'plugins').glob('*/*.py')):
        if is_tracked(str(path), tracked):
            yield path


def test_every_extension_route_checks_the_caller():
    seen, problems = 0, []
    for path in _extension_sources():
        functions = _module_functions(str(path))
        for name, function in functions.items():
            decorators = dict(_decorators(function))
            if 'route' not in decorators:
                continue
            seen += 1
            route = f'{path.stem}.{name}'
            called = _reachable_names(functions, name) | _called_names(function)
            if ROLE_DECORATORS & set(decorators) or called & (
                    AUTHORIZATION_PRIMITIVES | ATTRIBUTE_GATES | SHARED_GATES):
                continue
            if route not in EXTENSION_ROUTES:
                problems.append(f'{path.parent.parent.name}: {route}')
    assert seen > 40, 'the scan did not find the extension routes'
    assert not problems, (
        'Extension routes with no check of who is calling:\n  ' + '\n  '.join(problems))
