from datetime import datetime, timedelta, timezone
from decimal import Decimal
import math
import secrets
import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.inventory import (
    ProductInventoryConfig,
    PurchaseOrder,
    PurchaseOrderItem,
    StockAlert,
    StockMovement,
    Supplier,
)
from app.models.pos import Product, Transaction, TransactionItem
from app.schemas.inventory import (
    PurchaseOrderCreateRequest,
    PurchaseOrderReceiveRequest,
    StockOpnameRequest,
)


def ensure_inventory_config(
    db: Session,
    tenant_id: uuid.UUID,
    product_id: uuid.UUID,
) -> ProductInventoryConfig:
    """Fetch or create default EOQ/ROP inventory configuration for a product."""
    cfg = db.execute(
        select(ProductInventoryConfig).where(
            ProductInventoryConfig.tenant_id == tenant_id,
            ProductInventoryConfig.product_id == product_id,
        )
    ).scalar_one_or_none()
    if cfg:
        return cfg

    cfg = ProductInventoryConfig(
        tenant_id=tenant_id,
        product_id=product_id,
        calc_mode="auto",
        ordering_cost=Decimal("15000.00"),
        holding_cost_rate=Decimal("0.2000"),
        lead_time_days=2,
        safety_stock=2,
    )
    db.add(cfg)
    db.flush()
    return cfg


def calculate_product_eoq_rop(
    db: Session,
    tenant_id: uuid.UUID,
    product: Product,
    cfg: ProductInventoryConfig,
) -> ProductInventoryConfig:
    """Compute EOQ & ROP for a product from POS history (auto) or manual demand."""
    now = datetime.now(timezone.utc)
    thirty_days_ago = now - timedelta(days=30)

    if cfg.calc_mode == "auto":
        sold_30d = db.execute(
            select(func.coalesce(func.sum(TransactionItem.qty), 0))
            .join(Transaction, TransactionItem.transaction_id == Transaction.id)
            .where(
                Transaction.tenant_id == tenant_id,
                Transaction.status == "paid",
                Transaction.transacted_at >= thirty_days_ago,
                TransactionItem.product_id == product.id,
            )
        ).scalar_one()
        sold_int = int(sold_30d or 0)
        if sold_int > 0:
            daily_d = sold_int / 30.0
            annual_d = daily_d * 365.0
        else:
            annual_d = float(cfg.manual_annual_demand or 0)
            daily_d = annual_d / 365.0 if annual_d > 0 else 0.0
    else:
        annual_d = float(cfg.manual_annual_demand or 0)
        daily_d = annual_d / 365.0 if annual_d > 0 else 0.0

    if cfg.manual_holding_cost is not None and float(cfg.manual_holding_cost) > 0:
        holding_h = float(cfg.manual_holding_cost)
    else:
        holding_h = max(1.0, float(product.cost_price) * float(cfg.holding_cost_rate or Decimal("0.20")))

    ordering_s = float(cfg.ordering_cost or 0)
    if annual_d > 0 and ordering_s > 0:
        eoq = max(1, int(math.ceil(math.sqrt((2.0 * annual_d * ordering_s) / holding_h))))
    elif annual_d > 0:
        eoq = max(1, int(math.ceil(daily_d * 7)))
    else:
        eoq = 0

    rop = int(math.ceil((daily_d * cfg.lead_time_days) + cfg.safety_stock)) if (daily_d > 0 or cfg.safety_stock > 0) else 0

    cfg.avg_daily_demand = max(0, int(round(daily_d)))
    cfg.eoq_qty = eoq
    cfg.rop_level = rop
    cfg.last_calculated_at = now
    db.add(cfg)
    db.flush()
    return cfg


def sync_product_stock_alert(
    db: Session,
    tenant_id: uuid.UUID,
    product: Product,
    cfg: ProductInventoryConfig,
) -> StockAlert | None:
    """Create/update or resolve ROP alert based on current_stock vs rop_level."""
    now = datetime.now(timezone.utc)
    open_alerts = db.execute(
        select(StockAlert).where(
            StockAlert.tenant_id == tenant_id,
            StockAlert.product_id == product.id,
            StockAlert.status.in_(["open", "ordered"]),
        )
    ).scalars().all()

    should_alert = product.current_stock <= cfg.rop_level and (cfg.rop_level > 0 or product.current_stock == 0)

    if should_alert:
        alert_type = "out_of_stock" if product.current_stock == 0 else "below_rop"
        rec_eoq = cfg.eoq_qty if cfg.eoq_qty > 0 else max(1, (cfg.rop_level * 2) - product.current_stock)
        if open_alerts:
            alert = open_alerts[0]
            alert.alert_type = alert_type
            alert.stock_at_trigger = product.current_stock
            alert.rop_at_trigger = cfg.rop_level
            alert.recommended_eoq = rec_eoq
            db.add(alert)
            return alert

        alert = StockAlert(
            tenant_id=tenant_id,
            product_id=product.id,
            alert_type=alert_type,
            stock_at_trigger=product.current_stock,
            rop_at_trigger=cfg.rop_level,
            recommended_eoq=rec_eoq,
            status="open",
            triggered_at=now,
        )
        db.add(alert)
        db.flush()
        return alert

    for alert in open_alerts:
        alert.status = "resolved"
        alert.resolved_at = now
        db.add(alert)
    return None


def record_stock_movement(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    product_id: uuid.UUID,
    created_by: uuid.UUID | None,
    movement_type: str,
    qty_delta: int,
    stock_before: int,
    stock_after: int,
    reference_type: str | None = None,
    reference_id: uuid.UUID | None = None,
    notes: str | None = None,
) -> StockMovement:
    mv = StockMovement(
        tenant_id=tenant_id,
        product_id=product_id,
        created_by=created_by,
        movement_type=movement_type,
        qty_delta=qty_delta,
        stock_before=stock_before,
        stock_after=stock_after,
        reference_type=reference_type,
        reference_id=reference_id,
        notes=notes,
    )
    db.add(mv)
    return mv


def perform_stock_opname(
    db: Session,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    payload: StockOpnameRequest,
) -> tuple[Product, StockMovement]:
    """Adjust physical stock to actual count and record movement + sync ROP alert."""
    product = db.execute(
        select(Product).where(
            Product.id == payload.product_id,
            Product.tenant_id == tenant_id,
            Product.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRODUCT_NOT_FOUND", "message": "Produk tidak ditemukan."},
        )

    before = product.current_stock
    after = payload.actual_stock
    delta = after - before
    product.current_stock = after
    db.add(product)

    mv = record_stock_movement(
        db,
        tenant_id=tenant_id,
        product_id=product.id,
        created_by=actor_id,
        movement_type="opname_adjustment",
        qty_delta=delta,
        stock_before=before,
        stock_after=after,
        reference_type="stock_opname",
        notes=payload.notes or f"Stock opname fisik ({before} -> {after})",
    )

    cfg = ensure_inventory_config(db, tenant_id, product.id)
    calculate_product_eoq_rop(db, tenant_id, product, cfg)
    sync_product_stock_alert(db, tenant_id, product, cfg)
    return product, mv


def _generate_po_number(db: Session, tenant_id: uuid.UUID) -> str:
    now = datetime.now(timezone.utc)
    prefix = f"PO-{now:%Y%m}-"
    cnt = db.execute(
        select(func.count(PurchaseOrder.id)).where(
            PurchaseOrder.tenant_id == tenant_id,
            PurchaseOrder.po_number.like(f"{prefix}%"),
        )
    ).scalar_one()
    return f"{prefix}{int(cnt or 0) + 1:04d}-{secrets.token_hex(2).upper()}"


def create_purchase_order(
    db: Session,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    payload: PurchaseOrderCreateRequest,
) -> PurchaseOrder:
    supplier = db.execute(
        select(Supplier).where(
            Supplier.id == payload.supplier_id,
            Supplier.tenant_id == tenant_id,
            Supplier.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not supplier:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "SUPPLIER_NOT_FOUND", "message": "Supplier tidak ditemukan."},
        )

    product_ids = [i.product_id for i in payload.items]
    products = db.execute(
        select(Product).where(
            Product.tenant_id == tenant_id,
            Product.id.in_(product_ids),
            Product.deleted_at.is_(None),
        )
    ).scalars().all()
    prods_by_id = {p.id: p for p in products}
    if len(prods_by_id) != len(set(product_ids)):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRODUCT_NOT_FOUND", "message": "Salah satu produk PO tidak ditemukan."},
        )

    po_number = _generate_po_number(db, tenant_id)
    expected_date = payload.expected_date or (
        datetime.now(timezone.utc).date() + timedelta(days=supplier.default_lead_time_days)
    )

    po = PurchaseOrder(
        tenant_id=tenant_id,
        supplier_id=supplier.id,
        created_by=actor_id,
        po_number=po_number,
        status="ordered" if payload.submit_immediately else "draft",
        ordered_at=datetime.now(timezone.utc) if payload.submit_immediately else None,
        expected_date=expected_date,
        notes=payload.notes,
        total_cost=Decimal("0.00"),
    )
    db.add(po)
    db.flush()

    total_cost = Decimal("0.00")
    for item in payload.items:
        prod = prods_by_id[item.product_id]
        unit_cost = item.unit_cost if item.unit_cost is not None else prod.cost_price
        line_total = Decimal(unit_cost) * item.ordered_qty
        total_cost += line_total
        db.add(
            PurchaseOrderItem(
                tenant_id=tenant_id,
                purchase_order_id=po.id,
                product_id=prod.id,
                ordered_qty=item.ordered_qty,
                received_qty=0,
                unit_cost=unit_cost,
                line_total=line_total,
            )
        )

        # Link any open stock alerts for this product
        db.execute(
            update(StockAlert)
            .where(
                StockAlert.tenant_id == tenant_id,
                StockAlert.product_id == prod.id,
                StockAlert.status == "open",
            )
            .values(status="ordered", linked_po_id=po.id)
        )

    po.total_cost = total_cost
    db.add(po)
    return po


def receive_purchase_order(
    db: Session,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    po: PurchaseOrder,
    payload: PurchaseOrderReceiveRequest,
) -> PurchaseOrder:
    if po.status in ("received", "cancelled"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "PO_FINALIZED", "message": f"PO sudah berstatus '{po.status}'."},
        )

    items_by_id = {i.id: i for i in po.items}
    now = datetime.now(timezone.utc)

    # If no explicit items passed, receive remaining quantities for all items
    receive_map: dict[uuid.UUID, tuple[int, Decimal | None]] = {}
    if not payload.items:
        for item in po.items:
            rem = item.ordered_qty - item.received_qty
            if rem > 0:
                receive_map[item.id] = (rem, None)
    else:
        for req_item in payload.items:
            if req_item.item_id not in items_by_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "PO_ITEM_NOT_FOUND", "message": "Item PO tidak ditemukan."},
                )
            receive_map[req_item.item_id] = (req_item.received_qty, req_item.unit_cost)

    for item_id, (qty_in, new_cost) in receive_map.items():
        if qty_in <= 0:
            continue
        item = items_by_id[item_id]
        prod = db.execute(
            select(Product).where(Product.id == item.product_id, Product.tenant_id == tenant_id)
        ).scalar_one()

        before = prod.current_stock
        after = before + qty_in
        prod.current_stock = after
        if new_cost is not None:
            prod.cost_price = new_cost
            item.unit_cost = new_cost
            item.line_total = Decimal(new_cost) * item.ordered_qty
        elif item.unit_cost > 0:
            prod.cost_price = item.unit_cost

        item.received_qty += qty_in
        db.add(prod)
        db.add(item)

        record_stock_movement(
            db,
            tenant_id=tenant_id,
            product_id=prod.id,
            created_by=actor_id,
            movement_type="purchase_in",
            qty_delta=qty_in,
            stock_before=before,
            stock_after=after,
            reference_type="purchase_order",
            reference_id=po.id,
            notes=f"Penerimaan PO {po.po_number}",
        )

        cfg = ensure_inventory_config(db, tenant_id, prod.id)
        calculate_product_eoq_rop(db, tenant_id, prod, cfg)
        sync_product_stock_alert(db, tenant_id, prod, cfg)

    all_received = all(i.received_qty >= i.ordered_qty for i in po.items)
    po.status = "received" if all_received else "partial_received"
    if all_received:
        po.received_at = now
    po.total_cost = sum(Decimal(i.line_total) for i in po.items)
    db.add(po)
    return po
