"""Give cards an AIFactory project and backfill it from their repository."""

import sqlalchemy as sa
from alembic import op

revision = "c42a1e7b9d55"
down_revision = "a61fbc2d849e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cards", sa.Column("project_id", sa.String(128), nullable=True))
    op.execute(
        """
        UPDATE cards
        SET project_id = (
            SELECT r.aifactory_project_id
            FROM git_repository r
            WHERE r.id = cards.repository_id AND r.tenant_id = cards.tenant_id
        )
        WHERE project_id IS NULL
        """
    )
    op.create_index("ix_cards_tenant_id_project_id", "cards", ["tenant_id", "project_id"])


def downgrade() -> None:
    op.drop_index("ix_cards_tenant_id_project_id", table_name="cards")
    op.drop_column("cards", "project_id")
