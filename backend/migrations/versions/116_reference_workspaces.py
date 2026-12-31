"""Keep generated secrets and installed databases usable in their workspace.

References now stay inside the workspace of the service that uses them. Two
things the panel created itself were stored without a workspace, which means
Default: secrets from ``generate: true``, and databases it installed for a
manifest or a new framework app. Services in other workspaces would lose them.

Only links the panel recorded are followed. A name alone proves nothing.
"""
import json
import re
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = '116_reference_workspaces'
down_revision = '115_app_host_access'
branch_labels = None
depends_on = None

_TABLES = ('workspaces', 'projects', 'applications', 'environment_variables',
           'secret_vaults', 'secrets', 'deployment_jobs')


def _json(text):
    try:
        value = json.loads(text or '{}')
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def upgrade():
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if not all(inspector.has_table(name) for name in _TABLES):
        return
    tables = {name: sa.Table(name, sa.MetaData(), autoload_with=conn, resolve_fks=False)
              for name in _TABLES}
    default = conn.execute(sa.text(
        "SELECT id FROM workspaces WHERE slug = 'default'")).scalar()
    projects = dict(conn.execute(sa.text('SELECT id, workspace_id FROM projects')).all())
    apps = {row.id: row for row in conn.execute(sa.text(
        'SELECT id, name, workspace_id, project_id, user_id, created_at, deleted_at '
        'FROM applications'))}

    def workspace(app):
        return app.workspace_id or projects.get(app.project_id) or default

    _move_databases(conn, tables, apps, workspace, default)
    _copy_generated_secrets(conn, tables, apps, workspace, default)


def _move_databases(conn, tables, apps, workspace, default):
    jobs = conn.execute(sa.text(
        'SELECT id, kind, app_id, status, plan, result FROM deployment_jobs '
        "WHERE kind IN ('manifest.apply', 'framework.scaffold', 'template_install')")).all()
    installed = {job.id: _json(job.result).get('app_id')
                 for job in jobs if job.kind == 'template_install'}
    moves = {}
    for job in jobs:
        if job.kind == 'manifest.apply':
            steps = [row for row in _json(job.result).get('results') or []
                     if isinstance(row, dict) and isinstance(row.get('result'), dict)]
            plan = [step.get('payload') or {} for step in _json(job.plan).get('steps') or []]
            users = {row['result'].get('app_id') for row in steps} | {
                payload.get('app_id') for payload in plan}
            homes = {workspace(apps[i]) for i in users if i in apps and apps[i].project_id}
            found = [installed.get(row['result'].get('job_id')) for row in steps
                     if row.get('type') == 'provision_engine']
        elif job.kind == 'framework.scaffold' and _json(job.plan).get('add_database'):
            owner = apps.get(job.app_id)
            if owner is None:
                continue
            homes = {workspace(owner)}
            found = [row.id for row in apps.values()
                     if row.name == f'{owner.name}-db' and row.user_id == owner.user_id
                     and str(row.created_at) >= str(owner.created_at)]
        else:
            continue
        if len(homes) == 1:
            for app_id in found:
                moves.setdefault(app_id, set()).update(homes)
    table = tables['applications']
    for app_id, homes in moves.items():
        app = apps.get(app_id)
        if (app is None or len(homes) != 1 or homes == {default}
                or app.workspace_id is not None or app.project_id is not None):
            continue
        conn.execute(table.update().where(table.c.id == app_id).values(workspace_id=homes.pop()))


def _copy_generated_secrets(conn, tables, apps, workspace, default):
    vaults, secrets = tables['secret_vaults'], tables['secrets']
    source = conn.execute(sa.select(vaults).where(vaults.c.slug == 'manifest')).first()
    if source is None or source.created_by is not None:
        return
    home = source.workspace_id or default
    copies = {}
    env = tables['environment_variables']
    for var in conn.execute(sa.select(env.c.application_id, env.c.key, env.c.value_from)
                            .where(env.c.value_from.isnot(None))):
        app = apps.get(var.application_id)
        ref = _json(var.value_from)
        if app is None or ref.get('kind') != 'secret':
            continue
        generated = re.sub(r'[^a-z0-9]+', '_', f'{app.name}_{var.key}'.lower()).strip('_')
        if ref.get('secret') == generated and workspace(app) not in (None, home):
            copies.setdefault(workspace(app), set()).add(generated)
    now = datetime.utcnow()
    for workspace_id, names in sorted(copies.items()):
        target = None
        for name in sorted(names):
            # What the service has used until now: the first secret by that name.
            used = conn.execute(sa.select(secrets).where(secrets.c.name == name)
                                .order_by(secrets.c.id)).first()
            own = conn.execute(sa.select(secrets.c.id).join(
                vaults, vaults.c.id == secrets.c.vault_id).where(
                    secrets.c.name == name, vaults.c.workspace_id == workspace_id)).first()
            if used is None or used.vault_id != source.id or own is not None:
                continue
            if target is None:
                target = _vault(conn, vaults, workspace_id, now)
            conn.execute(secrets.insert().values(
                vault_id=target, name=name, encrypted_value=used.encrypted_value,
                description=used.description, expires_at=used.expires_at,
                created_at=now, updated_at=now))


def _vault(conn, vaults, workspace_id, now):
    found = conn.execute(sa.select(vaults.c.id).where(
        vaults.c.slug.like('manifest%'), vaults.c.created_by.is_(None),
        vaults.c.workspace_id == workspace_id)).scalar()
    if found:
        return found
    taken = {value.lower() for row in conn.execute(sa.select(vaults.c.name, vaults.c.slug))
             for value in row}
    number = 1
    while f'manifest-{number}' in taken:
        number += 1
    conn.execute(vaults.insert().values(
        name=f'Manifest-{number}', slug=f'manifest-{number}', workspace_id=workspace_id,
        description='Auto-generated manifest secrets', created_at=now, updated_at=now))
    return conn.execute(sa.select(vaults.c.id).where(
        vaults.c.slug == f'manifest-{number}')).scalar()


def downgrade():
    # The copies and assignments are harmless to the earlier code.
    pass
