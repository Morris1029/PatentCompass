"""Keep the selected answer and its alternatives in conversation history."""

import sqlalchemy as sa
from alembic import op

revision = "e45b0abcf619"
down_revision = "d91e6b830502"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("conversations", sa.Column("turn_revision", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("messages", sa.Column("answer_group_id", sa.Uuid(as_uuid=False), nullable=True))
    op.create_index("ix_messages_answer_group_id", "messages", ["answer_group_id"])
    op.add_column("messages", sa.Column("answer_hidden", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index("ix_research_runs_conversation_id", "research_runs", ["conversation_id"])


def downgrade():
    op.drop_index("ix_research_runs_conversation_id", table_name="research_runs")
    op.drop_column("messages", "answer_hidden")
    op.drop_index("ix_messages_answer_group_id", table_name="messages")
    op.drop_column("messages", "answer_group_id")
    op.drop_column("conversations", "turn_revision")
