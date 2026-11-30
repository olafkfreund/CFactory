"""Add the durable standup notes publication ledger (#601)."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6d1b3e04a601"
down_revision: str | Sequence[str] | None = "9c2f6a41d8e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

__all__ = ["branch_labels", "depends_on", "down_revision", "downgrade", "revision", "upgrade"]


def upgrade() -> None:
    op.create_table(
        "notes_publications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("operation_id", sa.String(36), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("project_id", sa.String(128), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("connection_id", sa.Integer(), nullable=False),
        sa.Column("host", sa.String(32), nullable=False),
        sa.Column("github_repository_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_url", sa.String(270), nullable=False),
        sa.Column("visibility", sa.String(7), nullable=False),
        sa.Column("path", sa.String(22), nullable=False),
        sa.Column("claimed_path", sa.String(22), nullable=True),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("branch", sa.String(64), nullable=False),
        sa.Column("base_branch", sa.String(255), nullable=False),
        sa.Column("base_sha", sa.String(40), nullable=False),
        sa.Column("head_sha", sa.String(40), nullable=True),
        sa.Column("phase", sa.String(24), nullable=False),
        sa.Column("pull_request_number", sa.BigInteger(), nullable=True),
        sa.UniqueConstraint("tenant_id", "operation_id", name="uq_notes_publication_operation"),
        sa.UniqueConstraint(
            "host", "github_repository_id", "claimed_path", name="uq_notes_publication_path"
        ),
    )


def downgrade() -> None:
    op.drop_table("notes_publications")
