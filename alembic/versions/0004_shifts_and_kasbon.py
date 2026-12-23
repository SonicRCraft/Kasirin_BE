"""add cashier_shifts, kasbon_records, kasbon_payments and transactions.shift_id

Revision ID: 0004_shifts_kasbon
Revises: 0003_phase3
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_shifts_kasbon"
down_revision: Union[str, Sequence[str], None] = "0003_phase3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "cashier_shifts",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("cashier_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default=sa.text("'open'"), nullable=False),
        sa.Column("opening_cash", sa.Numeric(precision=15, scale=2), server_default=sa.text("0"), nullable=False),
        sa.Column("expected_cash", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("closing_cash_actual", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("cash_difference", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("total_cash_sales", sa.Numeric(precision=15, scale=2), server_default=sa.text("0"), nullable=False),
        sa.Column("total_non_cash_sales", sa.Numeric(precision=15, scale=2), server_default=sa.text("0"), nullable=False),
        sa.Column("total_kasbon_sales", sa.Numeric(precision=15, scale=2), server_default=sa.text("0"), nullable=False),
        sa.Column("total_kasbon_cash_collected", sa.Numeric(precision=15, scale=2), server_default=sa.text("0"), nullable=False),
        sa.Column("transaction_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["cashier_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_shifts_tenant_opened",
        "cashier_shifts",
        ["tenant_id", sa.text("opened_at DESC")],
        unique=False,
    )
    op.create_index(
        "idx_shifts_cashier_status",
        "cashier_shifts",
        ["tenant_id", "cashier_id", "status"],
        unique=False,
    )

    op.create_table(
        "kasbon_records",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("transaction_id", sa.Uuid(), nullable=True),
        sa.Column("customer_name", sa.String(length=140), nullable=False),
        sa.Column("customer_phone", sa.String(length=30), nullable=True),
        sa.Column("total_amount", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("paid_amount", sa.Numeric(precision=15, scale=2), server_default=sa.text("0"), nullable=False),
        sa.Column("remaining_amount", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("status", sa.String(length=20), server_default=sa.text("'unpaid'"), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["transaction_id"], ["transactions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_kasbon_tenant_status",
        "kasbon_records",
        ["tenant_id", "status", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "kasbon_payments",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("kasbon_id", sa.Uuid(), nullable=False),
        sa.Column("shift_id", sa.Uuid(), nullable=True),
        sa.Column("amount", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("payment_method", sa.String(length=30), server_default=sa.text("'cash'"), nullable=False),
        sa.Column("received_by", sa.Uuid(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["kasbon_id"], ["kasbon_records.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["received_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["shift_id"], ["cashier_shifts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_kasbon_payments_kasbon",
        "kasbon_payments",
        ["tenant_id", "kasbon_id", sa.text("paid_at DESC")],
        unique=False,
    )

    op.add_column(
        "transactions",
        sa.Column("shift_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_transactions_shift_id",
        "transactions",
        "cashier_shifts",
        ["shift_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "idx_transactions_shift",
        "transactions",
        ["tenant_id", "shift_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_transactions_shift", table_name="transactions")
    op.drop_constraint("fk_transactions_shift_id", "transactions", type_="foreignkey")
    op.drop_column("transactions", "shift_id")

    op.drop_index("idx_kasbon_payments_kasbon", table_name="kasbon_payments")
    op.drop_table("kasbon_payments")

    op.drop_index("idx_kasbon_tenant_status", table_name="kasbon_records")
    op.drop_table("kasbon_records")

    op.drop_index("idx_shifts_cashier_status", table_name="cashier_shifts")
    op.drop_index("idx_shifts_tenant_opened", table_name="cashier_shifts")
    op.drop_table("cashier_shifts")
