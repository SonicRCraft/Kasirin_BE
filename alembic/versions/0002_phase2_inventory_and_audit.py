"""Phase 2 inventory (EOQ/ROP, PO, stock movements) and audit logs

Revision ID: 0002_phase2
Revises: 0001_phase1
Create Date: 2026-12-04 16:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_phase2"
down_revision: Union[str, None] = "0001_phase1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "suppliers",
        sa.Column("id", sa.Uuid(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("supplier_name", sa.String(length=150), nullable=False),
        sa.Column("contact_person", sa.String(length=120), nullable=True),
        sa.Column("phone", sa.String(length=30), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("default_lead_time_days", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("default_lead_time_days >= 0", name="ck_suppliers_lead_time_nonneg"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "product_inventory_configs",
        sa.Column("id", sa.Uuid(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("preferred_supplier_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("calc_mode", sa.String(length=20), server_default=sa.text("'auto'"), nullable=False),
        sa.Column("ordering_cost", sa.Numeric(precision=15, scale=2), server_default=sa.text("15000"), nullable=False),
        sa.Column("holding_cost_rate", sa.Numeric(precision=5, scale=4), server_default=sa.text("0.2000"), nullable=False),
        sa.Column("manual_annual_demand", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("manual_holding_cost", sa.Numeric(precision=15, scale=2), nullable=True),
        sa.Column("lead_time_days", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("safety_stock", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("avg_daily_demand", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("eoq_qty", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rop_level", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_calculated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("ordering_cost >= 0", name="ck_inv_cfg_ordering_nonneg"),
        sa.CheckConstraint("lead_time_days >= 0", name="ck_inv_cfg_lead_nonneg"),
        sa.CheckConstraint("safety_stock >= 0", name="ck_inv_cfg_safety_nonneg"),
        sa.ForeignKeyConstraint(["preferred_supplier_id"], ["suppliers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("product_id"),
    )

    op.create_table(
        "stock_movements",
        sa.Column("id", sa.Uuid(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("movement_type", sa.String(length=30), nullable=False),
        sa.Column("qty_delta", sa.Integer(), nullable=False),
        sa.Column("stock_before", sa.Integer(), nullable=False),
        sa.Column("stock_after", sa.Integer(), nullable=False),
        sa.Column("reference_type", sa.String(length=40), nullable=True),
        sa.Column("reference_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_stock_movements_product_date",
        "stock_movements",
        ["tenant_id", "product_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "purchase_orders",
        sa.Column("id", sa.Uuid(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("supplier_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("po_number", sa.String(length=60), nullable=False),
        sa.Column("status", sa.String(length=30), server_default=sa.text("'draft'"), nullable=False),
        sa.Column("total_cost", sa.Numeric(precision=15, scale=2), server_default=sa.text("0"), nullable=False),
        sa.Column("expected_date", sa.Date(), nullable=True),
        sa.Column("ordered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("uq_po_tenant_number", "purchase_orders", ["tenant_id", "po_number"], unique=True)

    op.create_table(
        "purchase_order_items",
        sa.Column("id", sa.Uuid(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("purchase_order_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("ordered_qty", sa.Integer(), nullable=False),
        sa.Column("received_qty", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("unit_cost", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.CheckConstraint("ordered_qty > 0", name="ck_po_items_ordered_pos"),
        sa.CheckConstraint("received_qty >= 0", name="ck_po_items_received_nonneg"),
        sa.CheckConstraint("unit_cost >= 0", name="ck_po_items_cost_nonneg"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["purchase_order_id"], ["purchase_orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "stock_alerts",
        sa.Column("id", sa.Uuid(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("alert_type", sa.String(length=30), nullable=False),
        sa.Column("stock_at_trigger", sa.Integer(), nullable=False),
        sa.Column("rop_at_trigger", sa.Integer(), nullable=False),
        sa.Column("recommended_eoq", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default=sa.text("'open'"), nullable=False),
        sa.Column("linked_po_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("triggered_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["linked_po_id"], ["purchase_orders.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_stock_alerts_tenant_open",
        "stock_alerts",
        ["tenant_id", "status"],
        postgresql_where=sa.text("status IN ('open', 'ordered')"),
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("actor_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("actor_name", sa.String(length=150), nullable=False),
        sa.Column("actor_role", sa.String(length=50), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("module", sa.String(length=50), nullable=False),
        sa.Column("entity_type", sa.String(length=60), nullable=True),
        sa.Column("entity_id", sa.String(length=64), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_audit_logs_tenant_date", "audit_logs", ["tenant_id", sa.text("created_at DESC")])
    op.create_index("idx_audit_logs_tenant_module", "audit_logs", ["tenant_id", "module"])
    op.create_index("idx_audit_logs_tenant_actor", "audit_logs", ["tenant_id", "actor_id"])


def downgrade() -> None:
    op.drop_index("idx_audit_logs_tenant_actor", table_name="audit_logs")
    op.drop_index("idx_audit_logs_tenant_module", table_name="audit_logs")
    op.drop_index("idx_audit_logs_tenant_date", table_name="audit_logs")
    op.drop_table("audit_logs")
    op.drop_index("idx_stock_alerts_tenant_open", table_name="stock_alerts")
    op.drop_table("stock_alerts")
    op.drop_table("purchase_order_items")
    op.drop_index("uq_po_tenant_number", table_name="purchase_orders")
    op.drop_table("purchase_orders")
    op.drop_index("idx_stock_movements_product_date", table_name="stock_movements")
    op.drop_table("stock_movements")
    op.drop_table("product_inventory_configs")
    op.drop_table("suppliers")
