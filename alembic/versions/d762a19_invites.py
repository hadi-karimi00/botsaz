"""Private, stable invite codes generated on first use."""

import sqlalchemy as sa
from alembic import op

revision = "d762a19"
down_revision = "f141095"


def upgrade():
    op.add_column("users", sa.Column("invite_code", sa.String(24)))
    op.create_unique_constraint("uq_users_invite_code", "users", ["invite_code"])
    op.create_index("ix_users_ref_by", "users", ["ref_by"])


def downgrade():
    op.drop_index("ix_users_ref_by", table_name="users")
    op.drop_column("users", "invite_code")
