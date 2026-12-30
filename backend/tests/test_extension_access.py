"""Bundled extensions follow the same access rules as the core API.

The route-authorization sweeps only cover ``app/api``, so each of these surfaces
had its own gap: other workspaces' servers, tunnels and desktops, FTP accounts,
cloud provider details, and badges for status pages that are not public.
"""
import importlib
import sys
from types import SimpleNamespace

import pytest

from app import db
from app.models.server import Server
from app.models.tunnel import Tunnel
from app.models.workspace import WorkspaceMember
from app.services import plugin_service

from factories import headers_for, make_server, make_user, make_workspace

# Installing hot-loads blueprints onto the live app, which needs a private one.
pytestmark = pytest.mark.fresh_app


@pytest.fixture
def install(app, tmp_path, monkeypatch):
    """Install a bundled extension from its source, and forget it afterwards."""
    backend, frontend = tmp_path / 'plugins_backend', tmp_path / 'plugins_frontend'
    backend.mkdir()
    frontend.mkdir()
    monkeypatch.setattr(plugin_service, 'BACKEND_PLUGINS_DIR', str(backend))
    monkeypatch.setattr(plugin_service, 'FRONTEND_PLUGINS_DIR', str(frontend))
    path = importlib.import_module('app.plugins').__path__
    path.append(str(backend))
    slugs = []

    def _install(slug):
        slugs.append(slug)
        plugin_service.install_builtin_extension(slug)
        return f'app.plugins.{slug}'

    yield _install
    path.remove(str(backend))
    for name in list(sys.modules):
        if any(name == f'app.plugins.{s}' or name.startswith(f'app.plugins.{s}.') for s in slugs):
            del sys.modules[name]


def _member(workspace, user, role):
    db.session.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role=role))
    db.session.commit()


# --- FTP -----------------------------------------------------------------

@pytest.mark.parametrize('path', ['config', 'users', 'connections', 'logs'])
@pytest.mark.parametrize('role', ['viewer', 'developer'])
def test_ftp_details_are_admin_only(app, client, auth_headers, install, path, role):
    install('serverkit-ftp')
    url = f'/api/v1/ftp/{path}'
    assert client.get(url, headers=headers_for(make_user(db, role=role))).status_code == 403
    assert client.get(url, headers=auth_headers).status_code != 403


# --- Cloud provisioning --------------------------------------------------

def test_cloud_reads_are_admin_only(app, client, auth_headers, install):
    install('serverkit-cloud-provision')
    reads = [r.rule for r in app.url_map.iter_rules()
             if r.rule.startswith('/api/v1/cloud/') and 'GET' in r.methods]
    assert reads
    developer = headers_for(make_user(db, role='developer'))
    for rule in reads:
        url = rule.replace('<int:provider_id>', '1').replace('<int:server_id>', '1')
        url = url.replace('<provider_type>', 'digitalocean')
        assert '<' not in url, rule
        assert client.get(url, headers=developer).status_code == 403, rule
        assert client.get(url, headers=auth_headers).status_code != 403, rule


# --- Status pages --------------------------------------------------------

def test_badge_needs_a_public_page(app, client, install):
    from app.models.status_page import StatusPage
    install('serverkit-status')
    for slug, public in (('open', True), ('hidden', False)):
        db.session.add(StatusPage(name=slug, slug=slug, is_public=public))
    db.session.commit()
    assert client.get('/api/v1/status/badge/open').status_code == 200
    assert client.get('/api/v1/status/badge/hidden').status_code == 404


# --- Remote access -------------------------------------------------------

@pytest.fixture
def tunnel(app, install):
    """A tunnel between two servers of a workspace, with its members."""
    install('serverkit-remote-access')
    workspace = make_workspace(db, 'theirs')
    edge = make_server(db, 'edge', workspace_id=workspace.id, status='online')
    private = make_server(db, 'private', workspace_id=workspace.id, status='online')
    row = Tunnel(name='t', edge_server_id=edge.id, private_server_id=private.id,
                 subnet='10.88.0.0/30', edge_wg_ip='10.88.0.1', private_wg_ip='10.88.0.2',
                 listen_port=51820, interface_name='skwg-test', status='active')
    db.session.add(row)
    db.session.commit()
    reader = make_user(db, role='developer')
    _member(workspace, reader, 'viewer')
    return {'id': row.id, 'edge': edge.id, 'private': private.id,
            'outsider': headers_for(make_user(db, role='developer')),
            'reader': headers_for(reader)}


def _tunnel_writes(tunnel):
    base = '/api/v1/tunnels'
    return [
        ('post', f'{base}/', {'edge_server_id': tunnel['edge'],
                              'private_server_id': tunnel['private']}),
        ('delete', f"{base}/{tunnel['id']}", None),
        ('post', f"{base}/{tunnel['id']}/services", {'hostname': 'a.example.com', 'port': 80}),
        ('delete', f"{base}/{tunnel['id']}/services/x", None),
    ]


def test_tunnels_of_other_workspaces_read_as_missing(client, tunnel):
    assert client.get('/api/v1/tunnels/', headers=tunnel['outsider']).get_json()['tunnels'] == []
    for path in ('', '/services'):
        url = f"/api/v1/tunnels/{tunnel['id']}{path}"
        assert client.get(url, headers=tunnel['outsider']).status_code == 404, url
    for method, url, body in _tunnel_writes(tunnel):
        response = getattr(client, method)(url, json=body, headers=tunnel['outsider'])
        assert response.status_code == 404, url
    assert Tunnel.query.count() == 1


def test_read_only_members_see_tunnels_but_do_not_change_them(client, tunnel):
    url = f"/api/v1/tunnels/{tunnel['id']}"
    assert client.get(url, headers=tunnel['reader']).status_code == 200
    for method, url, body in _tunnel_writes(tunnel):
        response = getattr(client, method)(url, json=body, headers=tunnel['reader'])
        assert response.status_code == 403, url
    assert Tunnel.query.count() == 1


def test_a_tunnel_is_saved_with_its_interface_name(app, client, auth_headers, install, monkeypatch):
    package = install('serverkit-remote-access')
    broker = importlib.import_module(f'{package}.tunnel_broker_service')
    monkeypatch.setattr(broker.agent_registry, 'get_agent',
                        lambda _id: SimpleNamespace(capabilities={'wireguard': True}))
    monkeypatch.setattr(broker.TunnelBrokerService, '_bring_up',
                        classmethod(lambda cls, *a, **k: None))
    edge = make_server(db, 'edge', status='online', ip_address='203.0.113.9')
    private = make_server(db, 'private', status='online')
    response = client.post('/api/v1/tunnels/', headers=auth_headers,
                           json={'edge_server_id': edge.id, 'private_server_id': private.id})
    assert response.status_code == 201, response.get_json()
    assert Tunnel.query.one().interface_name


def test_publishing_refuses_a_hostname_already_in_use(app, client, auth_headers, tunnel,
                                                      monkeypatch):
    from app.services.nginx_service import NginxService
    from app.services.site_domain_service import SiteDomainService
    monkeypatch.setattr(SiteDomainService, 'panel_host', classmethod(lambda cls: 'panel.example.com'))
    written = []
    monkeypatch.setattr(NginxService, 'create_site',
                        classmethod(lambda cls, **kw: written.append(kw) or {'success': False, 'error': 'x'}))
    response = client.post(f"/api/v1/tunnels/{tunnel['id']}/services", headers=auth_headers,
                           json={'hostname': 'Panel.example.com', 'port': 80})
    assert response.status_code == 409
    assert written == []


# --- Remote desktop ------------------------------------------------------

def test_desktops_of_other_workspaces_read_as_missing(app, client, monkeypatch):
    from app.services import agent_registry as registry_module
    module = importlib.import_module('app.plugins.serverkit-gui.blueprint')
    app.register_blueprint(module.gui_bp, url_prefix='/api/v1/server-gui')
    asked = []
    monkeypatch.setattr(registry_module.agent_registry, 'send_command',
                        lambda *a, **k: asked.append(a) or {'success': False, 'error': 'x'})
    workspace = make_workspace(db, 'theirs')
    server = make_server(db, 'box', workspace_id=workspace.id, status='online')
    own = Server.query.get(server.id)
    outsider, reader = make_user(db, role='developer'), make_user(db, role='developer')
    _member(workspace, reader, 'viewer')
    for path in ('capabilities', 'frame', 'synthetic'):
        url = f'/api/v1/server-gui/{own.id}/{path}'
        assert client.get(url, headers=headers_for(outsider)).status_code == 404, url
    for path in ('frame', 'synthetic'):
        url = f'/api/v1/server-gui/{own.id}/{path}'
        assert client.get(url, headers=headers_for(reader)).status_code == 403, url
    assert asked == []
