# Bucket: PER-APP read, ADMIN write. What a service asks for on the server is
# the panel admin's to allow, whoever owns the service.
"""What a service's compose project asks for on the server. Mounted under
``/api/v1/apps``.

  GET  /<app_id>/host-access        - what is allowed and what is waiting
  POST /<app_id>/host-access/allow  - ``{"items": [...]}``, exactly the waiting ones
"""
from flask import Blueprint, jsonify

from app.api._access import require_app
from app.api._request import json_object
from app.exceptions import ConflictError, ValidationError
from app.middleware.rbac import admin_required, viewer_required
from app.services.compose_access_service import ComposeAccessService

app_host_access_bp = Blueprint('app_host_access', __name__)


def _state(app):
    return {key: list(items) for key, items in app.host_access_state().items()}


@app_host_access_bp.route('/<int:app_id>/host-access', methods=['GET'])
@viewer_required
def get_host_access(app_id):
    return jsonify(_state(require_app(app_id)))


@app_host_access_bp.route('/<int:app_id>/host-access/allow', methods=['POST'])
@admin_required
def allow_host_access(app_id):
    app = require_app(app_id, write=True)
    items = json_object().get('items')
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise ValidationError('items must be a list of the access being allowed')
    if not ComposeAccessService.allow(app, items):
        raise ConflictError('What this service asks for has changed. Review it again.')
    return jsonify(_state(app))
