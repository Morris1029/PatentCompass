"""Index application pages in their two existing sort orders."""

import sqlalchemy as sa
from alembic import op

revision = "8c31524eba90"
down_revision = "c26ef3198ea2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_patent_scope_created", "patent_applications", ["dataset_version_id", "created_at", "id"])
    op.create_index("ix_patent_scope_date", "patent_applications", ["dataset_version_id", sa.text("application_date DESC"), "id"])


def downgrade():
    op.drop_index("ix_patent_scope_date", table_name="patent_applications")
    op.drop_index("ix_patent_scope_created", table_name="patent_applications")
