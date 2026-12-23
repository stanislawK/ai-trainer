"""add admin_api_reads table

Revision ID: 3cbf61e874e9
Revises: c4d8b2e5a179
Create Date: 2026-12-23 08:19:41.278455

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "3cbf61e874e9"
down_revision: str | Sequence[str] | None = "c4d8b2e5a179"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "admin_api_reads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("token_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column(
            "parameters",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("row_count", sa.BigInteger(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint("btrim(route) <> ''", name="admin_api_reads_route"),
        sa.CheckConstraint(
            "jsonb_typeof(parameters) = 'object'", name="admin_api_reads_parameters"
        ),
        sa.CheckConstraint("outcome IN ('ok', 'refused')", name="admin_api_reads_outcome"),
        sa.CheckConstraint("row_count IS NULL OR row_count >= 0", name="admin_api_reads_row_count"),
        sa.ForeignKeyConstraint(["token_id"], ["admin_tokens.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_admin_api_reads_created_at", "admin_api_reads", ["created_at"], unique=False
    )
    op.create_index("ix_admin_api_reads_token_id", "admin_api_reads", ["token_id"], unique=False)
    op.create_index("ix_admin_api_reads_user_id", "admin_api_reads", ["user_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_admin_api_reads_user_id", table_name="admin_api_reads")
    op.drop_index("ix_admin_api_reads_token_id", table_name="admin_api_reads")
    op.drop_index("ix_admin_api_reads_created_at", table_name="admin_api_reads")
    op.drop_table("admin_api_reads")
