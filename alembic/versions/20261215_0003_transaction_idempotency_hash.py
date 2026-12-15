"""add idempotency_hash to transactions

Revision ID: 20261215_0003
Revises: 20261215_0002
Create Date: 2026-12-15 00:00:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "20261215_0003"
down_revision: Union[str, None] = "20261215_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column("idempotency_hash", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("transactions", "idempotency_hash")
