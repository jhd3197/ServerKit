# Bucket: PER-APP read. The single-app status read gates on app
# visibility via require_app_member (viewer+); the all-apps roll-up covers the
# caller's own and shared apps.
"""REST surface for the centralized container status aggregator.

Mounted at /api/v1/status (registered in app/__init__.py).
"""

from flask import Blueprint, jsonify
from flask_jwt_extended import jwt_required

from app.api._access import visible_app_ids
from app.middleware.rbac import get_current_user, require_app_member
from app.services import container_status_service as css

container_status_bp = Blueprint('container_status', __name__)


@container_status_bp.route('/app/<int:app_id>', methods=['GET'])
@require_app_member()
def app_status(app_id):
    """Aggregated container status for a single application."""
    return jsonify(css.get_app_status(app_id))


@container_status_bp.route('/apps', methods=['GET'])
@jwt_required()
def apps_status():
    """Lightweight aggregated status for every application the caller can open.

    Returns {'statuses': [{app_id, status, total, healthy}, ...]}.
    """
    statuses = css.list_app_statuses()
    allowed = visible_app_ids(get_current_user())
    if allowed is not None:
        statuses = [s for s in statuses if s['app_id'] in allowed]
    return jsonify({'statuses': statuses})
