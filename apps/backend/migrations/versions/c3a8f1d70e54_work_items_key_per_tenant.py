"""Make a work item unique per tenant and correlation key (#710).

Downgrade fails, changing nothing, while two tenants share a key: remove or
rename one of those rows first. No row is ever deleted here.
"""

import sqlalchemy as sa
from alembic import op

revision = "c3a8f1d70e54"
down_revision = "b4f7a1c92d35"
branch_labels = None
depends_on = None

_OLD = "ix_work_items_correlation_key"
_NEW = "ix_work_items_tenant_id_correlation_key"


def upgrade() -> None:
    # The new unique index goes first, so uniqueness never lapses.
    op.create_index(
        _NEW, "work_items", ["tenant_id", "correlation_key"], unique=True, if_not_exists=True
    )
    op.drop_index(_OLD, "work_items", if_exists=True)
    op.create_index(_OLD, "work_items", ["correlation_key"], if_not_exists=True)


def downgrade() -> None:
    shared = op.get_bind().execute(
        sa.text(
            "SELECT correlation_key FROM work_items GROUP BY correlation_key HAVING COUNT(*) > 1"
        )
    )
    if keys := [row[0] for row in shared]:
        raise RuntimeError(f"two tenants share these correlation keys: {keys[:20]}")
    op.drop_index(_OLD, "work_items", if_exists=True)
    op.create_index(_OLD, "work_items", ["correlation_key"], unique=True)
    op.drop_index(_NEW, "work_items", if_exists=True)
