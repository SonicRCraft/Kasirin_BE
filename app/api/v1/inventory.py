from datetime import datetime, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.database import get_db
from app.core.deps import CurrentUserContext, require_permission, require_premium
from app.models.auth import User
from app.models.inventory import (
    ProductInventoryConfig,
    PurchaseOrder,
    StockAlert,
    StockMovement,
    Supplier,
)
from app.models.pos import Product
from app.schemas.inventory import (
    CreatePoFromAlertRequest,
    EoqRopProductRow,
    InventoryConfigUpdateRequest,
    PurchaseOrderCreateRequest,
    PurchaseOrderItemInput,
    PurchaseOrderItemResponse,
    PurchaseOrderReceiveRequest,
    PurchaseOrderResponse,
    StockAlertResponse,
    StockMovementResponse,
    StockOpnameRequest,
    SupplierCreateRequest,
    SupplierResponse,
)
from app.services.audit_service import extract_client_ip, record_audit_log
from app.services.inventory_service import (
    calculate_product_eoq_rop,
    create_purchase_order,
    ensure_inventory_config,
    perform_stock_opname,
    receive_purchase_order,
    sync_product_stock_alert,
)

router = APIRouter(dependencies=[Depends(require_premium)])


def _supplier_to_schema(s: Supplier) -> SupplierResponse:
    return SupplierResponse(
        id=s.id,
        supplier_name=s.supplier_name,
        contact_person=s.contact_person,
        phone=s.phone,
        address=s.address,
        default_lead_time_days=s.default_lead_time_days,
        is_active=s.is_active,
        created_at=s.created_at,
    )


def _po_to_schema(
    po: PurchaseOrder,
    supplier_name: str,
    created_by_name: str,
    products_by_id: dict[uuid.UUID, Product],
) -> PurchaseOrderResponse:
    return PurchaseOrderResponse(
        id=po.id,
        po_number=po.po_number,
        supplier_id=po.supplier_id,
        supplier_name=supplier_name,
        created_by_name=created_by_name,
        status=po.status,
        total_cost=float(po.total_cost),
        expected_date=po.expected_date,
        ordered_at=po.ordered_at,
        received_at=po.received_at,
        notes=po.notes,
        created_at=po.created_at,
        items=[
            PurchaseOrderItemResponse(
                id=it.id,
                product_id=it.product_id,
                product_name=products_by_id[it.product_id].product_name
                if it.product_id in products_by_id
                else "-",
                unit=products_by_id[it.product_id].unit if it.product_id in products_by_id else "pcs",
                ordered_qty=it.ordered_qty,
                received_qty=it.received_qty,
                unit_cost=float(it.unit_cost),
                line_total=float(it.line_total),
            )
            for it in po.items
        ],
    )


# ----------------- SUPPLIERS -----------------


@router.get("/suppliers", response_model=list[SupplierResponse])
def list_suppliers(
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> list[SupplierResponse]:
    rows = db.execute(
        select(Supplier)
        .where(Supplier.tenant_id == ctx.tenant.id, Supplier.deleted_at.is_(None))
        .order_by(Supplier.supplier_name.asc())
    ).scalars().all()
    return [_supplier_to_schema(s) for s in rows]


@router.post("/suppliers", response_model=SupplierResponse, status_code=status.HTTP_201_CREATED)
def create_supplier(
    payload: SupplierCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> SupplierResponse:
    s = Supplier(
        tenant_id=ctx.tenant.id,
        supplier_name=payload.supplier_name.strip(),
        contact_person=payload.contact_person.strip() if payload.contact_person else None,
        phone=payload.phone.strip() if payload.phone else None,
        address=payload.address,
        default_lead_time_days=payload.default_lead_time_days,
    )
    db.add(s)
    db.flush()

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="supplier.create",
        module="inventory",
        entity_type="supplier",
        entity_id=s.id,
        summary=f"Menambahkan supplier '{s.supplier_name}' (lead time {s.default_lead_time_days} hari)",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(s)
    return _supplier_to_schema(s)


@router.put("/suppliers/{supplier_id}", response_model=SupplierResponse)
def update_supplier(
    supplier_id: uuid.UUID,
    payload: SupplierCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> SupplierResponse:
    s = db.execute(
        select(Supplier).where(
            Supplier.id == supplier_id,
            Supplier.tenant_id == ctx.tenant.id,
            Supplier.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail={"code": "SUPPLIER_NOT_FOUND", "message": "Supplier tidak ditemukan."})

    s.supplier_name = payload.supplier_name.strip()
    s.contact_person = payload.contact_person.strip() if payload.contact_person else None
    s.phone = payload.phone.strip() if payload.phone else None
    s.address = payload.address
    s.default_lead_time_days = payload.default_lead_time_days
    db.add(s)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="supplier.update",
        module="inventory",
        entity_type="supplier",
        entity_id=s.id,
        summary=f"Memperbarui data supplier '{s.supplier_name}'",
        ip_address=extract_client_ip(request),
    )
    db.commit()
    db.refresh(s)
    return _supplier_to_schema(s)


@router.delete("/suppliers/{supplier_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_supplier(
    supplier_id: uuid.UUID,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> None:
    s = db.execute(
        select(Supplier).where(
            Supplier.id == supplier_id,
            Supplier.tenant_id == ctx.tenant.id,
            Supplier.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail={"code": "SUPPLIER_NOT_FOUND", "message": "Supplier tidak ditemukan."})

    s.is_active = False
    s.deleted_at = datetime.now(timezone.utc)
    db.add(s)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="supplier.delete",
        module="inventory",
        entity_type="supplier",
        entity_id=s.id,
        summary=f"Menghapus supplier '{s.supplier_name}'",
        ip_address=extract_client_ip(request),
    )
    db.commit()


# ----------------- EOQ & ROP -----------------


@router.get("/eoq-rop", response_model=list[EoqRopProductRow])
def list_eoq_rop(
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> list[EoqRopProductRow]:
    products = db.execute(
        select(Product)
        .where(Product.tenant_id == ctx.tenant.id, Product.deleted_at.is_(None))
        .order_by(Product.product_name.asc())
    ).scalars().all()

    suppliers_by_id = {
        s.id: s.supplier_name
        for s in db.execute(
            select(Supplier).where(Supplier.tenant_id == ctx.tenant.id, Supplier.deleted_at.is_(None))
        ).scalars().all()
    }

    configs_by_pid = {
        c.product_id: c
        for c in db.execute(
            select(ProductInventoryConfig).where(ProductInventoryConfig.tenant_id == ctx.tenant.id)
        ).scalars().all()
    }

    created_missing = False
    rows: list[EoqRopProductRow] = []
    for p in products:
        cfg = configs_by_pid.get(p.id)
        if not cfg:
            cfg = ensure_inventory_config(db, ctx.tenant.id, p.id)
            calculate_product_eoq_rop(db, ctx.tenant.id, p, cfg)
            sync_product_stock_alert(db, ctx.tenant.id, p, cfg)
            created_missing = True
        rows.append(
            EoqRopProductRow(
                product_id=p.id,
                product_name=p.product_name,
                sku=p.sku,
                unit=p.unit,
                cost_price=float(p.cost_price),
                current_stock=p.current_stock,
                preferred_supplier_id=cfg.preferred_supplier_id,
                preferred_supplier_name=suppliers_by_id.get(cfg.preferred_supplier_id)
                if cfg.preferred_supplier_id
                else None,
                calc_mode=cfg.calc_mode,
                ordering_cost=float(cfg.ordering_cost),
                holding_cost_rate=float(cfg.holding_cost_rate),
                manual_annual_demand=float(cfg.manual_annual_demand)
                if cfg.manual_annual_demand is not None
                else None,
                manual_holding_cost=float(cfg.manual_holding_cost)
                if cfg.manual_holding_cost is not None
                else None,
                lead_time_days=cfg.lead_time_days,
                safety_stock=cfg.safety_stock,
                avg_daily_demand=cfg.avg_daily_demand,
                eoq_qty=cfg.eoq_qty,
                rop_level=cfg.rop_level,
                needs_reorder=p.current_stock <= cfg.rop_level and (cfg.rop_level > 0 or p.current_stock == 0),
                last_calculated_at=cfg.last_calculated_at,
            )
        )

    if created_missing:
        db.commit()
    return rows


@router.put("/eoq-rop/{product_id}", response_model=EoqRopProductRow)
def update_eoq_rop_config(
    product_id: uuid.UUID,
    payload: InventoryConfigUpdateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> EoqRopProductRow:
    prod = db.execute(
        select(Product).where(
            Product.id == product_id,
            Product.tenant_id == ctx.tenant.id,
            Product.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not prod:
        raise HTTPException(status_code=404, detail={"code": "PRODUCT_NOT_FOUND", "message": "Produk tidak ditemukan."})

    sup_name = None
    if payload.preferred_supplier_id:
        sup = db.execute(
            select(Supplier).where(
                Supplier.id == payload.preferred_supplier_id,
                Supplier.tenant_id == ctx.tenant.id,
                Supplier.deleted_at.is_(None),
            )
        ).scalar_one_or_none()
        if not sup:
            raise HTTPException(status_code=404, detail={"code": "SUPPLIER_NOT_FOUND", "message": "Supplier tidak ditemukan."})
        sup_name = sup.supplier_name

    cfg = ensure_inventory_config(db, ctx.tenant.id, prod.id)
    cfg.preferred_supplier_id = payload.preferred_supplier_id
    cfg.calc_mode = payload.calc_mode
    cfg.ordering_cost = payload.ordering_cost
    cfg.holding_cost_rate = payload.holding_cost_rate
    cfg.manual_annual_demand = payload.manual_annual_demand
    cfg.manual_holding_cost = payload.manual_holding_cost
    cfg.lead_time_days = payload.lead_time_days
    cfg.safety_stock = payload.safety_stock

    calculate_product_eoq_rop(db, ctx.tenant.id, prod, cfg)
    sync_product_stock_alert(db, ctx.tenant.id, prod, cfg)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="inventory.config_update",
        module="inventory",
        entity_type="product",
        entity_id=prod.id,
        summary=f"Mengubah parameter EOQ/ROP '{prod.product_name}' -> EOQ={cfg.eoq_qty}, ROP={cfg.rop_level}",
        metadata={
            "calc_mode": cfg.calc_mode,
            "eoq_qty": cfg.eoq_qty,
            "rop_level": cfg.rop_level,
        },
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(cfg)
    return EoqRopProductRow(
        product_id=prod.id,
        product_name=prod.product_name,
        sku=prod.sku,
        unit=prod.unit,
        cost_price=float(prod.cost_price),
        current_stock=prod.current_stock,
        preferred_supplier_id=cfg.preferred_supplier_id,
        preferred_supplier_name=sup_name,
        calc_mode=cfg.calc_mode,
        ordering_cost=float(cfg.ordering_cost),
        holding_cost_rate=float(cfg.holding_cost_rate),
        manual_annual_demand=float(cfg.manual_annual_demand) if cfg.manual_annual_demand is not None else None,
        manual_holding_cost=float(cfg.manual_holding_cost) if cfg.manual_holding_cost is not None else None,
        lead_time_days=cfg.lead_time_days,
        safety_stock=cfg.safety_stock,
        avg_daily_demand=cfg.avg_daily_demand,
        eoq_qty=cfg.eoq_qty,
        rop_level=cfg.rop_level,
        needs_reorder=prod.current_stock <= cfg.rop_level and (cfg.rop_level > 0 or prod.current_stock == 0),
        last_calculated_at=cfg.last_calculated_at,
    )


@router.post("/eoq-rop/recalculate")
def recalculate_all_eoq_rop(
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> dict:
    products = db.execute(
        select(Product).where(Product.tenant_id == ctx.tenant.id, Product.deleted_at.is_(None))
    ).scalars().all()

    recalculated = 0
    alerts_open = 0
    for prod in products:
        cfg = ensure_inventory_config(db, ctx.tenant.id, prod.id)
        calculate_product_eoq_rop(db, ctx.tenant.id, prod, cfg)
        alert = sync_product_stock_alert(db, ctx.tenant.id, prod, cfg)
        recalculated += 1
        if alert and alert.status in ("open", "ordered"):
            alerts_open += 1

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="inventory.recalculate",
        module="inventory",
        summary=f"Menjalankan hitung ulang EOQ & ROP untuk {recalculated} produk ({alerts_open} butuh kulakan)",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    return {"recalculated": recalculated, "alerts_active": alerts_open}


# ----------------- STOCK MOVEMENTS & OPNAME -----------------


@router.get("/stock-movements", response_model=list[StockMovementResponse])
def list_stock_movements(
    product_id: uuid.UUID | None = Query(default=None),
    movement_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=300),
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> list[StockMovementResponse]:
    stmt = (
        select(StockMovement, Product.product_name, Product.unit, User.full_name)
        .join(Product, StockMovement.product_id == Product.id)
        .outerjoin(User, StockMovement.created_by == User.id)
        .where(StockMovement.tenant_id == ctx.tenant.id)
        .order_by(StockMovement.created_at.desc())
        .limit(limit)
    )
    if product_id:
        stmt = stmt.where(StockMovement.product_id == product_id)
    if movement_type:
        stmt = stmt.where(StockMovement.movement_type == movement_type)

    rows = db.execute(stmt).all()
    return [
        StockMovementResponse(
            id=mv.id,
            product_id=mv.product_id,
            product_name=pname,
            unit=unit,
            created_by_name=actor_name,
            movement_type=mv.movement_type,
            qty_delta=mv.qty_delta,
            stock_before=mv.stock_before,
            stock_after=mv.stock_after,
            reference_type=mv.reference_type,
            reference_id=mv.reference_id,
            notes=mv.notes,
            created_at=mv.created_at,
        )
        for mv, pname, unit, actor_name in rows
    ]


@router.post("/stock-opname", response_model=StockMovementResponse, status_code=status.HTTP_201_CREATED)
def submit_stock_opname(
    payload: StockOpnameRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> StockMovementResponse:
    prod, mv = perform_stock_opname(db, ctx.tenant.id, ctx.user.id, payload)
    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="inventory.opname",
        module="inventory",
        entity_type="product",
        entity_id=prod.id,
        summary=f"Stock opname '{prod.product_name}': {mv.stock_before} -> {mv.stock_after} (selisih {mv.qty_delta:+d})",
        metadata={
            "stock_before": mv.stock_before,
            "stock_after": mv.stock_after,
            "qty_delta": mv.qty_delta,
        },
        ip_address=extract_client_ip(request),
    )
    db.commit()
    db.refresh(mv)
    return StockMovementResponse(
        id=mv.id,
        product_id=mv.product_id,
        product_name=prod.product_name,
        unit=prod.unit,
        created_by_name=ctx.user.full_name,
        movement_type=mv.movement_type,
        qty_delta=mv.qty_delta,
        stock_before=mv.stock_before,
        stock_after=mv.stock_after,
        reference_type=mv.reference_type,
        reference_id=mv.reference_id,
        notes=mv.notes,
        created_at=mv.created_at,
    )


# ----------------- ALERTS & PURCHASE ORDERS -----------------


@router.get("/alerts", response_model=list[StockAlertResponse])
def list_stock_alerts(
    include_resolved: bool = Query(default=False),
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> list[StockAlertResponse]:
    stmt = (
        select(StockAlert, Product, ProductInventoryConfig, Supplier)
        .join(Product, StockAlert.product_id == Product.id)
        .outerjoin(ProductInventoryConfig, ProductInventoryConfig.product_id == Product.id)
        .outerjoin(Supplier, ProductInventoryConfig.preferred_supplier_id == Supplier.id)
        .where(StockAlert.tenant_id == ctx.tenant.id)
        .order_by(StockAlert.triggered_at.desc())
    )
    if not include_resolved:
        stmt = stmt.where(StockAlert.status.in_(["open", "ordered"]))

    rows = db.execute(stmt).all()
    return [
        StockAlertResponse(
            id=a.id,
            product_id=p.id,
            product_name=p.product_name,
            unit=p.unit,
            cost_price=float(p.cost_price),
            current_stock=p.current_stock,
            preferred_supplier_id=cfg.preferred_supplier_id if cfg else None,
            preferred_supplier_name=sup.supplier_name if sup else None,
            alert_type=a.alert_type,
            stock_at_trigger=a.stock_at_trigger,
            rop_at_trigger=a.rop_at_trigger,
            recommended_eoq=a.recommended_eoq,
            status=a.status,
            linked_po_id=a.linked_po_id,
            triggered_at=a.triggered_at,
            resolved_at=a.resolved_at,
        )
        for a, p, cfg, sup in rows
    ]


@router.post("/alerts/{alert_id}/dismiss", response_model=StockAlertResponse)
def dismiss_alert(
    alert_id: uuid.UUID,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> StockAlertResponse:
    row = db.execute(
        select(StockAlert, Product, ProductInventoryConfig, Supplier)
        .join(Product, StockAlert.product_id == Product.id)
        .outerjoin(ProductInventoryConfig, ProductInventoryConfig.product_id == Product.id)
        .outerjoin(Supplier, ProductInventoryConfig.preferred_supplier_id == Supplier.id)
        .where(StockAlert.id == alert_id, StockAlert.tenant_id == ctx.tenant.id)
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail={"code": "ALERT_NOT_FOUND", "message": "Peringatan tidak ditemukan."})

    alert, prod, cfg, sup = row
    alert.status = "dismissed"
    alert.resolved_at = datetime.now(timezone.utc)
    db.add(alert)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="alert.dismiss",
        module="inventory",
        entity_type="stock_alert",
        entity_id=alert.id,
        summary=f"Mengabaikan peringatan ROP untuk '{prod.product_name}'",
        ip_address=extract_client_ip(request),
    )
    db.commit()
    db.refresh(alert)
    return StockAlertResponse(
        id=alert.id,
        product_id=prod.id,
        product_name=prod.product_name,
        unit=prod.unit,
        cost_price=float(prod.cost_price),
        current_stock=prod.current_stock,
        preferred_supplier_id=cfg.preferred_supplier_id if cfg else None,
        preferred_supplier_name=sup.supplier_name if sup else None,
        alert_type=alert.alert_type,
        stock_at_trigger=alert.stock_at_trigger,
        rop_at_trigger=alert.rop_at_trigger,
        recommended_eoq=alert.recommended_eoq,
        status=alert.status,
        linked_po_id=alert.linked_po_id,
        triggered_at=alert.triggered_at,
        resolved_at=alert.resolved_at,
    )


@router.post("/alerts/{alert_id}/create-po", response_model=PurchaseOrderResponse, status_code=status.HTTP_201_CREATED)
def create_po_from_alert(
    alert_id: uuid.UUID,
    payload: CreatePoFromAlertRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> PurchaseOrderResponse:
    alert = db.execute(
        select(StockAlert).where(StockAlert.id == alert_id, StockAlert.tenant_id == ctx.tenant.id)
    ).scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail={"code": "ALERT_NOT_FOUND", "message": "Peringatan tidak ditemukan."})

    cfg = ensure_inventory_config(db, ctx.tenant.id, alert.product_id)
    supplier_id = payload.supplier_id or cfg.preferred_supplier_id
    if not supplier_id:
        first_sup = db.execute(
            select(Supplier.id).where(
                Supplier.tenant_id == ctx.tenant.id,
                Supplier.deleted_at.is_(None),
            ).limit(1)
        ).scalar_one_or_none()
        supplier_id = first_sup

    if not supplier_id:
        raise HTTPException(
            status_code=400,
            detail={"code": "NO_SUPPLIER", "message": "Tambahkan minimal 1 Supplier terlebih dahulu sebelum membuat PO."},
        )

    qty = payload.ordered_qty or max(1, alert.recommended_eoq or cfg.eoq_qty or 10)
    po = create_purchase_order(
        db,
        ctx.tenant.id,
        ctx.user.id,
        PurchaseOrderCreateRequest(
            supplier_id=supplier_id,
            notes=f"Dibuat otomatis dari Peringatan ROP (Saran EOQ: {qty})",
            submit_immediately=payload.submit_immediately,
            items=[PurchaseOrderItemInput(product_id=alert.product_id, ordered_qty=qty)],
        ),
    )
    alert.status = "ordered"
    alert.linked_po_id = po.id
    db.add(alert)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="po.create_from_alert",
        module="inventory",
        entity_type="purchase_order",
        entity_id=po.id,
        summary=f"Membuat Draft PO {po.po_number} (qty {qty}) dari Reorder Alert",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    return _load_single_po_response(db, ctx.tenant.id, po.id)


def _load_single_po_response(
    db: Session, tenant_id: uuid.UUID, po_id: uuid.UUID
) -> PurchaseOrderResponse:
    row = db.execute(
        select(PurchaseOrder, Supplier.supplier_name, User.full_name)
        .join(Supplier, PurchaseOrder.supplier_id == Supplier.id)
        .join(User, PurchaseOrder.created_by == User.id)
        .options(selectinload(PurchaseOrder.items))
        .where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == tenant_id)
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail={"code": "PO_NOT_FOUND", "message": "PO tidak ditemukan."})
    po, sup_name, creator_name = row
    pids = [i.product_id for i in po.items]
    prods = {
        p.id: p
        for p in db.execute(select(Product).where(Product.id.in_(pids))).scalars().all()
    }
    return _po_to_schema(po, sup_name, creator_name, prods)


@router.get("/purchase-orders", response_model=list[PurchaseOrderResponse])
def list_purchase_orders(
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> list[PurchaseOrderResponse]:
    rows = db.execute(
        select(PurchaseOrder, Supplier.supplier_name, User.full_name)
        .join(Supplier, PurchaseOrder.supplier_id == Supplier.id)
        .join(User, PurchaseOrder.created_by == User.id)
        .options(selectinload(PurchaseOrder.items))
        .where(PurchaseOrder.tenant_id == ctx.tenant.id)
        .order_by(PurchaseOrder.created_at.desc())
        .limit(100)
    ).all()
    all_pids = {it.product_id for po, _, _ in rows for it in po.items}
    prods = (
        {
            p.id: p
            for p in db.execute(select(Product).where(Product.id.in_(all_pids))).scalars().all()
        }
        if all_pids
        else {}
    )
    return [_po_to_schema(po, sup_name, creator_name, prods) for po, sup_name, creator_name in rows]


@router.post("/purchase-orders", response_model=PurchaseOrderResponse, status_code=status.HTTP_201_CREATED)
def create_po(
    payload: PurchaseOrderCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> PurchaseOrderResponse:
    po = create_purchase_order(db, ctx.tenant.id, ctx.user.id, payload)
    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="po.create",
        module="inventory",
        entity_type="purchase_order",
        entity_id=po.id,
        summary=f"Membuat Purchase Order {po.po_number} senilai Rp {int(po.total_cost):,}",
        ip_address=extract_client_ip(request),
    )
    db.commit()
    return _load_single_po_response(db, ctx.tenant.id, po.id)


@router.post("/purchase-orders/{po_id}/order", response_model=PurchaseOrderResponse)
def mark_po_ordered(
    po_id: uuid.UUID,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> PurchaseOrderResponse:
    po = db.execute(
        select(PurchaseOrder).where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == ctx.tenant.id)
    ).scalar_one_or_none()
    if not po:
        raise HTTPException(status_code=404, detail={"code": "PO_NOT_FOUND", "message": "PO tidak ditemukan."})
    if po.status != "draft":
        raise HTTPException(status_code=409, detail={"code": "INVALID_PO_STATUS", "message": "Hanya PO draft yang dapat dikirim."})

    po.status = "ordered"
    po.ordered_at = datetime.now(timezone.utc)
    db.add(po)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="po.order",
        module="inventory",
        entity_type="purchase_order",
        entity_id=po.id,
        summary=f"Mengirim Purchase Order {po.po_number} ke supplier",
        ip_address=extract_client_ip(request),
    )
    db.commit()
    return _load_single_po_response(db, ctx.tenant.id, po.id)


@router.post("/purchase-orders/{po_id}/receive", response_model=PurchaseOrderResponse)
def receive_po(
    po_id: uuid.UUID,
    payload: PurchaseOrderReceiveRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> PurchaseOrderResponse:
    po = db.execute(
        select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.items))
        .where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == ctx.tenant.id)
    ).scalar_one_or_none()
    if not po:
        raise HTTPException(status_code=404, detail={"code": "PO_NOT_FOUND", "message": "PO tidak ditemukan."})

    po = receive_purchase_order(db, ctx.tenant.id, ctx.user.id, po, payload)
    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="po.receive",
        module="inventory",
        entity_type="purchase_order",
        entity_id=po.id,
        summary=f"Menerima barang PO {po.po_number} (status: {po.status})",
        ip_address=extract_client_ip(request),
    )
    db.commit()
    return _load_single_po_response(db, ctx.tenant.id, po.id)


@router.post("/purchase-orders/{po_id}/cancel", response_model=PurchaseOrderResponse)
def cancel_po(
    po_id: uuid.UUID,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("inventory.manage")),
    db: Session = Depends(get_db),
) -> PurchaseOrderResponse:
    po = db.execute(
        select(PurchaseOrder).where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == ctx.tenant.id)
    ).scalar_one_or_none()
    if not po:
        raise HTTPException(status_code=404, detail={"code": "PO_NOT_FOUND", "message": "PO tidak ditemukan."})
    if po.status in ("received", "cancelled"):
        raise HTTPException(status_code=409, detail={"code": "INVALID_PO_STATUS", "message": "PO tidak dapat dibatalkan."})

    po.status = "cancelled"
    db.add(po)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="po.cancel",
        module="inventory",
        entity_type="purchase_order",
        entity_id=po.id,
        summary=f"Membatalkan Purchase Order {po.po_number}",
        ip_address=extract_client_ip(request),
    )
    db.commit()
    return _load_single_po_response(db, ctx.tenant.id, po.id)
