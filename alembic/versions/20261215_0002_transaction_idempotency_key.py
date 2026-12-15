"""add idempotency_key to transactions

Revision ID: 20261215_0002
Revises: 20260730_0001
Create Date: 2026-12-15 00:00:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "20261215_0002"
down_revision: Union[str, None] = "20260730_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column("idempotency_key", sa.String(), nullable=True),
    )
    op.create_unique_constraint(
        "uq_transactions_tenant_idempotency_key",
        "transactions",
        ["tenant_id", "idempotency_key"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_transactions_tenant_idempotency_key",
        "transactions",
        type_="unique",
    )
    op.drop_column("transactions", "idempotency_key")
