"""Cover valid embedding metadata without reading the vector payload for every search."""

import sqlalchemy as sa
from alembic import op

revision = "e73b4205c9ad"
down_revision = "8c31524eba90"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_patent_embeddings_valid_cover", "patent_embeddings",
                    ["application_id", "model", "text_sha256"], postgresql_include=["id", "dimension"],
                    postgresql_where=sa.text("dimension = vector_dims(embedding) AND vector_norm(embedding) > 0"))


def downgrade():
    op.drop_index("ix_patent_embeddings_valid_cover", table_name="patent_embeddings")
