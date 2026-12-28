"""Maintain the exact UTF-8 title/abstract digest without rereading text on every search."""

import sqlalchemy as sa
from alembic import op

revision = "36c1d7f054b2"
down_revision = "e73b4205c9ad"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE FUNCTION patentcompass_text_digest(text, text) RETURNS text
        LANGUAGE SQL IMMUTABLE STRICT PARALLEL SAFE AS $$
        SELECT pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to($1 || pg_catalog.chr(10) || $2, 'UTF8')), 'hex')
        $$""")
    op.add_column("patent_applications", sa.Column("search_text_sha256", sa.String(64),
        sa.Computed("patentcompass_text_digest(title, abstract)", persisted=True), nullable=False))
    op.create_index("ix_patent_application_digest_cover", "patent_applications", ["id"],
                    postgresql_include=["dataset_version_id", "search_text_sha256"])


def downgrade():
    op.drop_index("ix_patent_application_digest_cover", table_name="patent_applications")
    op.drop_column("patent_applications", "search_text_sha256")
    op.execute("DROP FUNCTION patentcompass_text_digest(text, text)")
