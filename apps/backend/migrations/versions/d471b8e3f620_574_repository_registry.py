"""Track repository provenance and link legacy cards to unambiguous repositories."""

import sqlalchemy as sa
from alembic import op

revision = "d471b8e3f620"
down_revision = "c42a1e7b9d55"
branch_labels = None
depends_on = None

__all__ = ["branch_labels", "depends_on", "down_revision", "downgrade", "revision", "upgrade"]


def upgrade() -> None:
    op.add_column(
        "git_repository",
        sa.Column("import_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "git_repository",
        sa.Column("source", sa.String(8), nullable=False, server_default="manual"),
    )

    # Count path matches before checking project_id so an assignment cannot
    # turn an ambiguous path into a match for the wrong upstream repository.
    op.execute(
        """
        UPDATE cards
        SET repository_id = r.id,
            project_id = COALESCE(cards.project_id, r.aifactory_project_id)
        FROM (
            SELECT c.id AS card_id, MIN(r.id) AS repository_id
            FROM cards c
            JOIN git_repository r ON r.tenant_id = c.tenant_id
                AND substr(trim(c.issue_ref), 1, length(r.project) + 1) = r.project || '#'
            WHERE c.repository_id IS NULL
                AND length(trim(c.issue_ref)) > length(r.project) + 1
                AND length(c.issue_ref) - length(replace(c.issue_ref, '#', '')) = 1
            GROUP BY c.id
            HAVING COUNT(*) = 1
        ) m
        JOIN git_repository r ON r.id = m.repository_id
        WHERE cards.id = m.card_id
            AND (cards.project_id IS NULL OR cards.project_id = r.aifactory_project_id)
        """
    )


def downgrade() -> None:
    # Keep the links: the previous revision already understands both card columns.
    with op.batch_alter_table("git_repository") as batch:
        batch.drop_column("source")
        batch.drop_column("import_enabled")
