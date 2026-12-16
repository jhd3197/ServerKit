"""Remember a WordPress network's type and domain.

A subdomain network needs ``*.<network domain>`` in its nginx server_name.
The vhost is rebuilt from database rows (deploys, drift repair, restores),
so the network type and domain live on the site rather than in WordPress
alone.
"""
import sqlalchemy as sa
from alembic import op

revision = '113_wordpress_multisite_mode'
down_revision = '112_agent_permission_levels'
branch_labels = None
depends_on = None

COLUMNS = [
    ('multisite_mode', sa.String(20)),
    ('network_domain', sa.String(255)),
]


def upgrade():
    existing = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('wordpress_sites')}
    for name, kind in COLUMNS:
        if name not in existing:
            op.add_column('wordpress_sites', sa.Column(name, kind, nullable=True))


def downgrade():
    with op.batch_alter_table('wordpress_sites') as batch:
        for name, _ in reversed(COLUMNS):
            batch.drop_column(name)
