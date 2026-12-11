"""Store issue state intents and issue creation attempts on cards."""

import sqlalchemy as sa
from alembic import op

revision = "4a9f3e6b21c8"
down_revision = "d471b8e3f620"
branch_labels = None
depends_on = None

__all__ = ["branch_labels", "depends_on", "down_revision", "downgrade", "revision", "upgrade"]


def upgrade() -> None:
    op.add_column("cards", sa.Column("issue_state_wanted", sa.String(8), nullable=True))
    op.add_column(
        "cards", sa.Column("issue_state_rev", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column("cards", sa.Column("issue_create_attempt", sa.String(36), nullable=True))
    op.add_column("cards", sa.Column("issue_create_target", sa.String(512), nullable=True))
    op.add_column("cards", sa.Column("issue_create_started_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("cards") as batch:
        batch.drop_column("issue_create_started_at")
        batch.drop_column("issue_create_target")
        batch.drop_column("issue_create_attempt")
        batch.drop_column("issue_state_rev")
        batch.drop_column("issue_state_wanted")
