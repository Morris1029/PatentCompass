"""Keep provenance for frozen web materials.

Revision ID: d91e6b830502
Revises: c874b29ec401
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "d91e6b830502"
down_revision = "c874b29ec401"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("materials", sa.Column("source_metadata", postgresql.JSONB(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("materials", "source_metadata")
