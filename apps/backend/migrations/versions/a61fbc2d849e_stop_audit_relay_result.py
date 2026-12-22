"""Store the signed relay result on the stop reservation's audit row."""

import sqlalchemy as sa
from alembic import op

revision = "a61fbc2d849e"
down_revision = "6d1b3e04a601"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("audit_entries", sa.Column("relay_result", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_entries", "relay_result")
