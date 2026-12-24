"""Record which tenant each audit entry belongs to (#679).

Existing rows stay NULL: they are signed without a tenant, and belong to the
whole deployment.
"""

import sqlalchemy as sa
from alembic import op

revision = "b4f7a1c92d35"
down_revision = "e1a6c3f0b636"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("audit_entries", sa.Column("tenant_id", sa.String(length=64), nullable=True))
    op.create_index("ix_audit_entries_tenant_id", "audit_entries", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_audit_entries_tenant_id", "audit_entries")
    with op.batch_alter_table("audit_entries") as batch:
        batch.drop_column("tenant_id")
