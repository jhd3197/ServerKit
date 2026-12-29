# Bucket: PER-APP. The per-app extension routes
# (/<app_id>/extensions) address one installed engine, so they gate on
# can_access_app; the catalog reads above them list only the installed engines
# the caller can open, and every mutation is admin-only.
"""Database engine catalog + install, prefix ``/api/v1/databases/engines``.

Deliberately thin. There is no engine model and no engine install mechanism
here: the catalog is composed from templates carrying an ``engine:`` block, and
an install delegates to the same deployment-job pipeline every other template
install uses -- so the UI can navigate straight to the deploy console.

Lifecycle (start / stop / uninstall) is app lifecycle. Use
``POST /api/v1/apps/<id>/start``, ``/stop`` and ``DELETE /api/v1/apps/<id>``
(which preserves an engine's data volumes unless ``?remove_data=true``).

Extensions live under the same prefix but are a different shape: they get no
container, so installing one executes a statement against an engine that is
already running rather than creating a deployment job. See
``app/services/database_engine_extension_service.py``.
"""
import logging

from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from app.middleware.rbac import admin_required, get_current_user
from app.services import database_engine_extension_service as extensions
from app.services import database_engine_service as engines
from app.services.deployment_job_service import DeploymentJobService
from app.services.template_service import TemplateService
from app.api._access import require_app, visible_app_ids
from app.api._request import json_object

logger = logging.getLogger(__name__)

database_engines_bp = Blueprint('database_engines', __name__)


def _visible_instances(catalog, allowed):
    """The extension catalog, naming only the installed engines in *allowed*
    (None: all of them)."""
    if allowed is None:
        return catalog
    keys = ('compatible_instances', 'incompatible_instances')
    return [{**item, **{k: [i for i in item[k] if i in allowed] for k in keys if k in item}}
            for item in catalog]


@database_engines_bp.route('', methods=['GET'])
@jwt_required()
def list_database_engines():
    """The installable engine catalog plus the installed engines the caller can open.

    ``catalog`` is every available template declaring an ``engine:`` block --
    bundled, operator-authored, or pulled in by a synced template repository.
    Nothing here is hardcoded: dropping a new engine YAML into the templates
    directory is enough to make it appear.
    """
    live = request.args.get('live', 'true').lower() != 'false'
    catalog = engines.engine_catalog()
    allowed = visible_app_ids(get_current_user())
    extension_catalog = _visible_instances(extensions.extension_catalog(), allowed)
    installed = [row for row in engines.installed_engines(live_status=live)
                 if allowed is None or row['app_id'] in allowed]
    return jsonify({
        'catalog': catalog,
        'installed': installed,
        # The drawer renders engines and extensions together; one round trip.
        # Every entry carries family 'Extension' -- deliberately NOT merged into
        # `families`, which stays the engine-family filter it has always been.
        'extensions': extension_catalog,
        'extension_family': TemplateService.EXTENSION_FAMILY if extension_catalog else None,
        # Derived from the catalog so the UI never carries its own family list.
        'families': engines.catalog_families(catalog),
    }), 200


@database_engines_bp.route('', methods=['POST'])
@admin_required
def install_database_engine():
    """Install an engine by installing its template.

    Answers with whatever the template pipeline returns (``job_id`` + the job),
    so the caller navigates to the deploy console exactly as it would for any
    other template install.
    """
    data = json_object(optional=True)

    plan = engines.plan_install(
        template_id=data.get('template_id'),
        version=data.get('version'),
        instance_name=data.get('instance_name'),
        port=data.get('port'),
        expose_public=bool(data.get('expose_public', False)),
        initial_database=data.get('initial_database'),
        variables=data.get('variables') or {},
    )
    if 'error' in plan:
        status = plan.pop('status_code', 400)
        return jsonify(plan), status

    result = DeploymentJobService.install_template(
        template_id=data.get('template_id'),
        app_name=plan['app_name'],
        user_variables=plan['variables'],
        user_id=get_jwt_identity(),
        server_id=data.get('server_id') or data.get('target_server_id'),
        wait=bool(data.get('wait', False)),
    )
    if not result.get('success'):
        return jsonify(result), 400

    result['engine'] = plan['engine']
    result['app_name'] = plan['app_name']
    if plan.get('warning'):
        result['warning'] = plan['warning']

    status = (result.get('job') or {}).get('status')
    return jsonify(result), 201 if status == 'succeeded' else 202


# ── extensions ───────────────────────────────────────────────────────────────
# An extension has no container: it is a statement run against an engine that
# is already up. These routes sit under the engines prefix because that is where
# the catalog is entered from, but nothing here creates a deployment job.

@database_engines_bp.route('/extensions', methods=['GET'])
@jwt_required()
def list_engine_extensions():
    """Every declared extension, with who can host it.

    Composed from ``<templates>/extensions/*.yaml``: dropping one in is enough
    to make it appear, exactly as for an engine. Each entry carries ``hosts``
    (engine templates that speak its protocol), ``provided_by`` (those whose
    image actually ships it) and the installed instance ids split into
    ``compatible_instances`` / ``incompatible_instances``.
    """
    allowed = visible_app_ids(get_current_user())
    return jsonify({'extensions': _visible_instances(extensions.extension_catalog(), allowed),
                    'family': TemplateService.EXTENSION_FAMILY}), 200


@database_engines_bp.route('/<int:app_id>/extensions', methods=['GET'])
@jwt_required()
def list_instance_extensions(app_id):
    """Every extension judged against ONE installed engine.

    ``?probe=true`` asks the engine itself what it can load instead of
    inferring it from the image name -- slower (a docker exec per extension),
    authoritative, and the only way to see what is already installed.
    """
    require_app(app_id)

    probe = request.args.get('probe', 'false').lower() == 'true'
    result = extensions.instance_extensions(app_id, probe=probe)
    if 'error' in result:
        # Popped BEFORE serializing: the transport code is not part of the body.
        status = result.pop('status_code', 400)
        return jsonify(result), status
    return jsonify(result), 200


@database_engines_bp.route('/<int:app_id>/extensions', methods=['POST'])
@admin_required
def install_engine_extension(app_id):
    """Install an extension into a database on this engine.

    Answers 409 with a ``remedy`` when the engine's image cannot ship the
    extension -- the statement is never attempted in that case, so the operator
    gets "your image does not carry this, install X instead" rather than a raw
    ``could not open extension control file``.
    """
    data = json_object(optional=True)
    result = extensions.install_extension(
        app_id,
        extension_id=data.get('extension_id') or data.get('id'),
        database=data.get('database'),
    )
    if 'error' in result:
        status = result.pop('status_code', 400)
        return jsonify(result), status
    return jsonify(result), 201
