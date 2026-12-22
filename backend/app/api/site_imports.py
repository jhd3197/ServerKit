"""Site imports API — migrate a control-panel backup archive into ServerKit.

Mounted at /api/v1/imports (see app/__init__.py blueprint registration).
All routes are admin-only: an import writes files, creates apps and touches
the database engine.
"""
import json

from flask import Blueprint, jsonify, request
from sqlalchemy import update

from app import db
from app.middleware.rbac import admin_required, get_current_user
from app.models.site_import import SiteImport
from app.services.site_import_service import SiteImportError, SiteImportService
from app.api._request import json_object

site_imports_bp = Blueprint('site_imports', __name__)


@site_imports_bp.route('/upload', methods=['POST'])
@admin_required
def upload_archive():
    """Accept a backup archive upload; returns the token to pass as
    source.upload_path when creating the import."""
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    uploaded = request.files['file']
    if not uploaded or not uploaded.filename:
        return jsonify({'error': 'No file selected'}), 400
    try:
        upload_path = SiteImportService.save_upload(uploaded)
    except SiteImportError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'upload_path': upload_path}), 201


@site_imports_bp.route('/ssh/probe', methods=['POST'])
@admin_required
def probe_ssh_source():
    """Preflight an SSH import source: test the connection, list the docroot,
    sniff the stack. Linux-only runtime — returns 501 on a host
    that can't run ssh (e.g. Windows dev) so the wizard can message it."""
    data = json_object(optional=True)
    source = data.get('source') or data
    try:
        result = SiteImportService.probe_ssh(source)
    except SiteImportError as exc:
        return jsonify({'error': str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({'error': str(exc), 'code': 'LINUX_ONLY'}), 501
    return jsonify(result), 200


@site_imports_bp.route('', methods=['POST'])
@admin_required
def create_import():
    data = json_object(optional=True)
    user = get_current_user()
    try:
        imp = SiteImportService.create(
            source_type=data.get('source_type') or 'cpanel',
            source=data.get('source') or {},
            options=data.get('options') or {},
            user_id=user.id if user else None,
        )
    except SiteImportError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'import': imp.to_dict()}), 201


@site_imports_bp.route('', methods=['GET'])
@admin_required
def list_imports():
    return jsonify({'imports': [i.to_dict(log_lines=0) for i in
                                SiteImportService.list()]})


@site_imports_bp.route('/<int:import_id>', methods=['GET'])
@admin_required
def get_import(import_id):
    imp = SiteImportService.get(import_id)
    if not imp:
        return jsonify({'error': 'Import not found'}), 404
    return jsonify({'import': imp.to_dict(log_lines=500)})


@site_imports_bp.route('/<int:import_id>/analyze', methods=['POST'])
@admin_required
def analyze_import(import_id):
    imp = SiteImportService.get(import_id)
    if not imp:
        return jsonify({'error': 'Import not found'}), 404
    if imp.status in ('analyzing', 'running', 'completed') or imp.get_result():
        return jsonify({'error': 'Start a new import to analyse another backup.'}), 409
    job = SiteImportService.enqueue_analyze(imp)
    return jsonify({'job_id': job.id}), 202


def _options(imp, data):
    provided = data.get('options', {})
    if not isinstance(provided, dict):
        raise SiteImportError('Import options must be an object.')
    merged = {**imp.get_options(), **provided}
    if imp.get_result() and merged != imp.get_options():
        raise SiteImportError('Retry with the original import options.')
    return merged


@site_imports_bp.route('/<int:import_id>/plan', methods=['POST'])
@admin_required
def plan_import(import_id):
    """Review the exact file, database and scheduled job selection without writes."""
    imp = SiteImportService.get(import_id)
    if not imp:
        return jsonify({'error': 'Import not found'}), 404
    if imp.status not in ('analyzed', 'failed'):
        return jsonify({'error': 'Analyse the backup before planning the import.'}), 409
    try:
        options = _options(imp, json_object(optional=True))
        plan = SiteImportService.selection(imp, options).plan
    except SiteImportError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'plan': plan})


@site_imports_bp.route('/<int:import_id>/run', methods=['POST'])
@admin_required
def run_import(import_id):
    imp = SiteImportService.get(import_id)
    if not imp:
        return jsonify({'error': 'Import not found'}), 404
    if imp.status not in ('analyzed', 'failed'):
        return jsonify({'error': "Import must be analysed before it can run "
                                 f"(status: {imp.status})"}), 409
    data = json_object(optional=True)
    from_step = data.get('from_step') or None
    if imp.current_step == 'analyze' or from_step != imp.current_step:
        return jsonify({'error': 'Run the analysis or retry only the failed step.'}), 409
    try:
        options = _options(imp, data)
        selected = SiteImportService.selection(imp, options)
    except SiteImportError as exc:
        return jsonify({'error': str(exc)}), 400

    # Claim before publishing. Two open reviews must not enqueue conflicting
    # plans while waiting for a worker. The worker revalidates staged files.
    result = imp.get_result() or {
        'plan': selected.plan, 'warnings': selected.plan['warnings'],
    }
    claimed = db.session.execute(update(SiteImport).where(
        SiteImport.id == import_id, SiteImport.status == imp.status,
        SiteImport.current_step == imp.current_step, SiteImport.analysis == imp.analysis,
    ).values(status='running', current_step='queued', options=json.dumps(options),
             result=json.dumps(result), error=None))
    if not claimed.rowcount:
        db.session.rollback()
        return jsonify({'error': 'Import changed. Refresh the import.'}), 409
    try:
        job = SiteImportService.enqueue_run(imp, from_step=from_step)
        db.session.commit()
    except Exception:
        db.session.rollback()
        if imp.status == 'running' and imp.current_step == 'queued':
            imp.status, imp.current_step = 'failed', from_step
            imp.error = 'Failed to queue the import. Retry this step.'
            db.session.commit()
        raise
    return jsonify({'job_id': job.id}), 202


@site_imports_bp.route('/<int:import_id>', methods=['DELETE'])
@admin_required
def delete_import(import_id):
    imp = SiteImportService.get(import_id)
    if not imp:
        return jsonify({'error': 'Import not found'}), 404
    if imp.status in ('analyzing', 'running'):
        return jsonify({'error': f'Import is currently {imp.status}'}), 409
    SiteImportService.delete(imp)
    return jsonify({'message': 'Import deleted'})
