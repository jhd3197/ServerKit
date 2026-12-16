"""Make assignment and plugin references match the server UUID column."""
import sqlalchemy as sa
from alembic import op

revision = '114_server_reference_types'
down_revision = '113_wordpress_multisite_mode'
branch_labels = None
depends_on = None

_TABLES = ('agent_plugin_installs', 'server_template_assignments')


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for table in _TABLES:
        if not inspector.has_table(table):
            continue
        column = next(col for col in inspector.get_columns(table) if col['name'] == 'server_id')
        if isinstance(column['type'], sa.Integer):
            with op.batch_alter_table(table) as batch:
                batch.alter_column('server_id', existing_type=column['type'],
                                   type_=sa.String(36), existing_nullable=False,
                                   postgresql_using='server_id::varchar(36)')


def downgrade():
    # Integer conversion would destroy real UUIDs. The earlier readers
    # accept string IDs (SQLite already stored those UUIDs as text).
    pass
