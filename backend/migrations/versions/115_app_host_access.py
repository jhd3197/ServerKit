"""Remember what a service's compose project may use on the server."""
import sqlalchemy as sa
from alembic import op

revision = '115_app_host_access'
down_revision = '114_server_reference_types'
branch_labels = None
depends_on = None


def _columns():
    return {col['name'] for col in sa.inspect(op.get_bind()).get_columns('applications')}


def upgrade():
    # NULL marks rows from before the check. The first start fills them in.
    if 'host_access' not in _columns():
        op.add_column('applications', sa.Column('host_access', sa.Text(), nullable=True))


def downgrade():
    if 'host_access' in _columns():
        with op.batch_alter_table('applications') as batch:
            batch.drop_column('host_access')
