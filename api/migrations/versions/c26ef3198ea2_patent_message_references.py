"""Persist the verified patent references attached to a conversation message."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c26ef3198ea2"
down_revision = "e45b0abcf619"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("patent_references", postgresql.JSONB(), nullable=False,
                                      server_default=sa.text("'[]'::jsonb")))


def downgrade():
    op.drop_column("messages", "patent_references")
