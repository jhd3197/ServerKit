"""Tunnels API (roadmap Phase 1 — #9).

Brokers WireGuard pairings between two agents (a public-IP edge + a NAT'd
private host) so a service behind NAT can be reached over the tunnel.
See docs/REMOTE_ACCESS_ROADMAP.md.
"""

from flask import Blueprint, request, jsonify
from flask_jwt_extended import jwt_required, get_jwt_identity

from app.models.server import Server
from app.models.tunnel import Tunnel
from .tunnel_broker_service import TunnelBrokerService, TunnelBrokerError
from .tunnel_publish_service import TunnelPublishService, TunnelPublishError
from app.middleware.rbac import developer_required, get_current_user
from app.services.workspace_service import WorkspaceService

tunnels_bp = Blueprint('tunnels', __name__)


def _error(e):
    return jsonify({'error': e.message, 'code': e.code}), e.status


def _refuse_server(server_id, *, write):
    """An error response unless the caller may use this server, else None. A
    server of a workspace they are not in reads as missing."""
    user = get_current_user()
    server = WorkspaceService.get_accessible_server(user, server_id)
    if server is None:
        return jsonify({'error': 'server not found', 'code': 'NOT_FOUND'}), 404
    if write and not WorkspaceService.can_write_in_workspace(user, server.workspace_id):
        return jsonify({'error': 'You have read-only access to this workspace',
                        'code': 'READ_ONLY'}), 403
    return None


def _refuse_tunnel(tunnel_id, *, write=False):
    """The same rule for a tunnel: it takes access to both of its servers."""
    tunnel = Tunnel.query.get(tunnel_id)
    if tunnel is None:
        return jsonify({'error': 'tunnel not found', 'code': 'NOT_FOUND'}), 404
    for server_id in (tunnel.edge_server_id, tunnel.private_server_id):
        refused = _refuse_server(server_id, write=write)
        if refused and refused[1] == 404:
            return jsonify({'error': 'tunnel not found', 'code': 'NOT_FOUND'}), 404
        if refused:
            return refused
    return None


@tunnels_bp.route('/', methods=['GET'])
@jwt_required()
def list_tunnels():
    mine = WorkspaceService.filter_accessible_servers(
        Server.query, get_current_user()).with_entities(Server.id)
    tunnels = (Tunnel.query
               .filter(Tunnel.edge_server_id.in_(mine), Tunnel.private_server_id.in_(mine))
               .order_by(Tunnel.created_at.desc()).all())
    return jsonify({'tunnels': [t.to_dict() for t in tunnels]})


@tunnels_bp.route('/', methods=['POST'])
@jwt_required()
@developer_required
def create_tunnel():
    data = request.get_json(silent=True) or {}
    edge = (data.get('edge_server_id') or '').strip()
    private = (data.get('private_server_id') or '').strip()
    name = (data.get('name') or '').strip() or None
    if not edge or not private:
        return jsonify({'error': 'edge_server_id and private_server_id are required'}), 400
    refused = _refuse_server(edge, write=True) or _refuse_server(private, write=True)
    if refused:
        return refused
    try:
        tunnel = TunnelBrokerService.create_tunnel(edge, private, name=name, user_id=get_jwt_identity())
    except TunnelBrokerError as e:
        return _error(e)
    body = tunnel.to_dict()
    fw = TunnelBrokerService.firewall_hint(tunnel.listen_port)
    auto = getattr(tunnel, 'firewall_status', None)
    if auto is not None:
        fw['auto_open'] = auto  # outcome of the agent-driven open (#10)
    body['firewall'] = fw
    return jsonify(body), 201


@tunnels_bp.route('/<tunnel_id>', methods=['GET'])
@jwt_required()
def get_tunnel(tunnel_id):
    refused = _refuse_tunnel(tunnel_id)
    if refused:
        return refused
    try:
        tunnel = TunnelBrokerService.get_tunnel(tunnel_id)
    except TunnelBrokerError as e:
        return _error(e)
    # Default: refresh live status. Pass ?refresh=0 for the cached row only.
    if request.args.get('refresh', '1') in ('0', 'false', 'no'):
        return jsonify({'tunnel': tunnel.to_dict()})
    try:
        return jsonify(TunnelBrokerService.refresh_status(tunnel, user_id=get_jwt_identity()))
    except TunnelBrokerError as e:
        return _error(e)


@tunnels_bp.route('/<tunnel_id>', methods=['DELETE'])
@jwt_required()
@developer_required
def delete_tunnel(tunnel_id):
    refused = _refuse_tunnel(tunnel_id, write=True)
    if refused:
        return refused
    try:
        TunnelBrokerService.teardown_tunnel(tunnel_id, user_id=get_jwt_identity())
    except TunnelBrokerError as e:
        return _error(e)
    return jsonify({'success': True})


# ---- exposed services (Phase 2: publish a service over a tunnel) --------

@tunnels_bp.route('/<tunnel_id>/services', methods=['GET'])
@jwt_required()
def list_services(tunnel_id):
    refused = _refuse_tunnel(tunnel_id)
    if refused:
        return refused
    services = TunnelPublishService.list_for_tunnel(tunnel_id)
    return jsonify({'services': [s.to_dict() for s in services]})


@tunnels_bp.route('/<tunnel_id>/services', methods=['POST'])
@jwt_required()
@developer_required
def publish_service(tunnel_id):
    refused = _refuse_tunnel(tunnel_id, write=True)
    if refused:
        return refused
    data = request.get_json(silent=True) or {}
    hostname = (data.get('hostname') or '').strip()
    port = data.get('port')
    if not hostname or port is None:
        return jsonify({'error': 'hostname and port are required'}), 400
    try:
        svc, steps = TunnelPublishService.publish(
            tunnel_id, hostname, port,
            require_auth=bool(data.get('require_auth')),
            auth_username=(data.get('auth_username') or '').strip() or None,
            auth_password=data.get('auth_password'),
            ssl=data.get('ssl', True),
            email=(data.get('email') or '').strip() or None,
            user_id=get_jwt_identity(),
        )
    except TunnelPublishError as e:
        return _error(e)
    body = svc.to_dict()
    body['steps'] = steps
    return jsonify(body), 201


@tunnels_bp.route('/<tunnel_id>/services/<service_id>', methods=['DELETE'])
@jwt_required()
@developer_required
def unpublish_service(tunnel_id, service_id):
    refused = _refuse_tunnel(tunnel_id, write=True)
    if refused:
        return refused
    try:
        TunnelPublishService.unpublish(service_id, tunnel_id=tunnel_id, user_id=get_jwt_identity())
    except TunnelPublishError as e:
        return _error(e)
    return jsonify({'success': True})
