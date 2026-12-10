"""Phase 3 offline POS idempotency (client_tx_id)

Revision ID: 0003_phase3
Revises: 0002_phase2
Create Date: 2026-12-04 16:20:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_phase3"
down_revision: Union[str, None] = "0002_phase2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column("client_tx_id", sa.String(length=80), nullable=True),
    )
    op.create_index(
        "uq_transactions_tenant_client_tx",
        "transactions",
        ["tenant_id", "client_tx_id"],
        unique=True,
        postgresql_where=sa.text("client_tx_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_transactions_tenant_client_tx", table_name="transactions")
    op.drop_column("transactions", "client_tx_id")
