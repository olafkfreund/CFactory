"""Record which writers and repositories each work item came from (#636)."""

import sqlalchemy as sa
from alembic import op

revision = "e1a6c3f0b636"
down_revision = "4a9f3e6b21c8"
branch_labels = None
depends_on = None

__all__ = ["branch_labels", "depends_on", "down_revision", "downgrade", "revision", "upgrade"]


def upgrade() -> None:
    op.add_column("work_items", sa.Column("repo_reports", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("work_items") as batch:
        batch.drop_column("repo_reports")
