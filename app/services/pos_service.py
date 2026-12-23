from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app.models.auth import Tenant, User
from app.models.pos import Product, Transaction, TransactionItem
from app.models.shift_kasbon import CashierShift, KasbonPayment, KasbonRecord
from app.schemas.pos import CheckoutRequest
from app.services.audit_service import record_audit_log
from app.services.inventory_service import (
    calculate_product_eoq_rop,
    ensure_inventory_config,
    record_stock_movement,
    sync_product_stock_alert,
)
from app.services.receipt_pdf import store_receipt_pdf_to_minio

WIB = timezone(timedelta(hours=7))


def _generate_invoice_number(db: Session, tenant_id: uuid.UUID, tx_time: datetime) -> str:
    date_str = tx_time.astimezone(WIB).strftime("%Y%m%d")
    prefix = f"INV-{date_str}-"
    existing = db.execute(
        select(Transaction.invoice_number).where(
            Transaction.tenant_id == tenant_id,
            Transaction.invoice_number.like(f"{prefix}%"),
        )
    ).scalars().all()
    max_seq = 0
    for inv in existing:
        tail = inv[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:04d}"


def process_pos_checkout(
    db: Session,
    tenant: Tenant,
    cashier: User,
    cashier_role: str,
    payload: CheckoutRequest,
    is_premium: bool = False,
    ip_address: str | None = None,
    is_offline_sync: bool = False,
) -> tuple[Transaction, list[TransactionItem], bool]:
    """Atomically deduct stock, record stock_movements, check ROP alerts, save tx & audit log.

    Returns (transaction, items, already_existed) for idempotent client_tx_id handling.
    """
    if payload.client_tx_id:
        existing_tx = db.execute(
            select(Transaction)
            .options(selectinload(Transaction.items))
            .where(
                Transaction.tenant_id == tenant.id,
                Transaction.client_tx_id == payload.client_tx_id,
            )
        ).scalar_one_or_none()
        if existing_tx:
            return existing_tx, list(existing_tx.items), True

    if payload.payment_method == "kasbon" and not (payload.customer_name and payload.customer_name.strip()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "KASBON_CUSTOMER_REQUIRED",
                "message": "Nama pelanggan wajib diisi untuk transaksi Kasbon.",
            },
        )

    tx_time = payload.transacted_at or datetime.now(timezone.utc)
    if tx_time.tzinfo is None:
        tx_time = tx_time.replace(tzinfo=timezone.utc)

    product_ids = [item.product_id for item in payload.items]

    products = db.execute(
        select(Product).where(
            Product.tenant_id == tenant.id,
            Product.id.in_(product_ids),
            Product.deleted_at.is_(None),
            Product.is_active.is_(True),
        )
    ).scalars().all()
    products_by_id = {p.id: p for p in products}

    if len(products_by_id) != len(set(product_ids)):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRODUCT_NOT_FOUND", "message": "Salah satu produk tidak ditemukan atau tidak aktif."},
        )

    qty_by_product: dict[uuid.UUID, int] = {}
    for item in payload.items:
        qty_by_product[item.product_id] = qty_by_product.get(item.product_id, 0) + item.qty

    stock_snapshots: dict[uuid.UUID, tuple[int, int]] = {}
    for pid, total_qty in qty_by_product.items():
        stock_before = products_by_id[pid].current_stock
        res = db.execute(
            update(Product)
            .where(
                Product.id == pid,
                Product.tenant_id == tenant.id,
                Product.current_stock >= total_qty,
                Product.deleted_at.is_(None),
            )
            .values(current_stock=Product.current_stock - total_qty)
            .returning(Product.current_stock)
        )
        updated = res.first()
        if not updated:
            prod = products_by_id[pid]
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "INSUFFICIENT_STOCK",
                    "message": f"Stok '{prod.product_name}' tidak mencukupi (tersisa {prod.current_stock} {prod.unit}).",
                },
            )
        stock_after = int(updated[0])
        products_by_id[pid].current_stock = stock_after
        stock_snapshots[pid] = (stock_before, stock_after)

    subtotal = Decimal("0.00")
    tx_items: list[TransactionItem] = []

    for item in payload.items:
        prod = products_by_id[item.product_id]
        unit_price = Decimal(prod.selling_price)
        line_gross = unit_price * item.qty
        line_disc = min(item.discount_amount, line_gross)
        line_total = line_gross - line_disc
        subtotal += line_total

        tx_items.append(
            TransactionItem(
                tenant_id=tenant.id,
                product_id=prod.id,
                product_name_snapshot=prod.product_name,
                unit_snapshot=prod.unit,
                qty=item.qty,
                cost_price_snapshot=Decimal(prod.cost_price),
                unit_price=unit_price,
                discount_amount=line_disc,
                line_total=line_total,
            )
        )

    discount_amount = min(payload.discount_amount, subtotal)
    total_amount = subtotal - discount_amount + payload.tax_amount

    if payload.payment_method == "cash" and payload.amount_paid < total_amount:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INSUFFICIENT_PAYMENT",
                "message": "Nominal uang tunai kurang dari total belanja.",
            },
        )

    if payload.payment_method == "cash":
        amount_paid = payload.amount_paid
        change_amount = max(Decimal("0.00"), amount_paid - total_amount)
    elif payload.payment_method == "kasbon":
        amount_paid = min(max(Decimal("0.00"), payload.amount_paid), total_amount)
        change_amount = Decimal("0.00")
    else:
        amount_paid = max(payload.amount_paid, total_amount)
        change_amount = max(Decimal("0.00"), amount_paid - total_amount)

    active_shift = db.execute(
        select(CashierShift)
        .where(
            CashierShift.tenant_id == tenant.id,
            CashierShift.cashier_id == cashier.id,
            CashierShift.status == "open",
        )
        .order_by(CashierShift.opened_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    invoice_number = _generate_invoice_number(db, tenant.id, tx_time)

    tx = Transaction(
        tenant_id=tenant.id,
        cashier_id=cashier.id,
        shift_id=active_shift.id if active_shift else None,
        invoice_number=invoice_number,
        client_tx_id=payload.client_tx_id,
        subtotal=subtotal,
        discount_amount=discount_amount,
        tax_amount=payload.tax_amount,
        total_amount=total_amount,
        amount_paid=amount_paid,
        change_amount=change_amount,
        payment_method=payload.payment_method,
        status="paid",
        notes=payload.notes,
        transacted_at=tx_time,
    )
    db.add(tx)
    db.flush()

    for ti in tx_items:
        ti.transaction_id = tx.id
        db.add(ti)

    if payload.payment_method == "kasbon":
        remaining_kasbon = total_amount - amount_paid
        if remaining_kasbon > Decimal("0.00"):
            kasbon_status = "partial" if amount_paid > Decimal("0.00") else "unpaid"
            kasbon = KasbonRecord(
                tenant_id=tenant.id,
                transaction_id=tx.id,
                customer_name=payload.customer_name.strip(),  # type: ignore[union-attr]
                customer_phone=payload.customer_phone.strip() if payload.customer_phone else None,
                total_amount=total_amount,
                paid_amount=amount_paid,
                remaining_amount=remaining_kasbon,
                status=kasbon_status,
                due_date=payload.due_date,
                notes=payload.notes,
                created_by=cashier.id,
            )
            db.add(kasbon)
            db.flush()

            if amount_paid > Decimal("0.00"):
                db.add(
                    KasbonPayment(
                        tenant_id=tenant.id,
                        kasbon_id=kasbon.id,
                        shift_id=tx.shift_id,
                        amount=amount_paid,
                        payment_method="cash",
                        received_by=cashier.id,
                        notes=f"DP Tunai transaksi {invoice_number}",
                    )
                )

    for pid, total_qty in qty_by_product.items():
        before, after = stock_snapshots[pid]
        record_stock_movement(
            db,
            tenant_id=tenant.id,
            product_id=pid,
            created_by=cashier.id,
            movement_type="sale_out",
            qty_delta=-total_qty,
            stock_before=before,
            stock_after=after,
            reference_type="transaction",
            reference_id=tx.id,
            notes=f"Penjualan POS {invoice_number}" + (" (Sync Offline)" if is_offline_sync else ""),
        )
        if is_premium:
            prod = products_by_id[pid]
            cfg = ensure_inventory_config(db, tenant.id, pid)
            calculate_product_eoq_rop(db, tenant.id, prod, cfg)
            sync_product_stock_alert(db, tenant.id, prod, cfg)

    record_audit_log(
        db,
        tenant_id=tenant.id,
        actor_id=cashier.id,
        actor_name=cashier.full_name,
        actor_role=cashier_role,
        action="pos.checkout",
        module="pos",
        entity_type="transaction",
        entity_id=tx.id,
        summary=(
            f"Transaksi POS {invoice_number} ({payload.payment_method.upper()}) "
            f"senilai Rp {int(total_amount):,}" + (" [Sync Offline]" if is_offline_sync else "")
        ),
        metadata={
            "invoice_number": invoice_number,
            "total_amount": float(total_amount),
            "payment_method": payload.payment_method,
            "shift_id": str(tx.shift_id) if tx.shift_id else None,
            "item_count": sum(qty_by_product.values()),
            "offline_synced": is_offline_sync,
            "client_tx_id": payload.client_tx_id,
        },
        ip_address=ip_address,
    )

    db.commit()
    db.refresh(tx)

    try:
        receipt_key = store_receipt_pdf_to_minio(tenant, tx, tx_items, cashier.full_name)
        tx.receipt_object_key = receipt_key
        db.commit()
        db.refresh(tx)
    except Exception:
        pass

    return tx, tx_items, False


def void_pos_transaction(
    db: Session,
    tenant_id: uuid.UUID,
    tx_id: uuid.UUID,
    actor: User,
    actor_role: str,
    reason: str | None,
    is_premium: bool = False,
    ip_address: str | None = None,
) -> Transaction:
    """Void a paid transaction, restore stock, void linked kasbon, record movement & audit."""
    tx = db.execute(
        select(Transaction).where(
            Transaction.id == tx_id,
            Transaction.tenant_id == tenant_id,
        )
    ).scalar_one_or_none()

    if not tx:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "TRANSACTION_NOT_FOUND", "message": "Transaksi tidak ditemukan."},
        )
    if tx.status == "voided":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "ALREADY_VOIDED", "message": "Transaksi sudah dibatalkan sebelumnya."},
        )

    items = db.execute(
        select(TransactionItem).where(
            TransactionItem.transaction_id == tx.id,
            TransactionItem.tenant_id == tenant_id,
        )
    ).scalars().all()

    for item in items:
        prod = db.execute(
            select(Product).where(Product.id == item.product_id, Product.tenant_id == tenant_id)
        ).scalar_one()
        before = prod.current_stock
        after = before + item.qty
        prod.current_stock = after
        db.add(prod)

        record_stock_movement(
            db,
            tenant_id=tenant_id,
            product_id=prod.id,
            created_by=actor.id,
            movement_type="void_return",
            qty_delta=item.qty,
            stock_before=before,
            stock_after=after,
            reference_type="transaction",
            reference_id=tx.id,
            notes=f"Pengembalian stok void {tx.invoice_number}",
        )

        if is_premium:
            cfg = ensure_inventory_config(db, tenant_id, prod.id)
            sync_product_stock_alert(db, tenant_id, prod, cfg)

    linked_kasbon = db.execute(
        select(KasbonRecord).where(
            KasbonRecord.tenant_id == tenant_id,
            KasbonRecord.transaction_id == tx.id,
        )
    ).scalar_one_or_none()
    if linked_kasbon and linked_kasbon.status != "voided":
        linked_kasbon.status = "voided"
        linked_kasbon.remaining_amount = Decimal("0.00")
        db.add(linked_kasbon)

    tx.status = "voided"
    tx.voided_at = datetime.now(timezone.utc)
    tx.voided_by = actor.id
    if reason:
        tx.notes = f"[VOID] {reason}"

    record_audit_log(
        db,
        tenant_id=tenant_id,
        actor_id=actor.id,
        actor_name=actor.full_name,
        actor_role=actor_role,
        action="pos.void",
        module="pos",
        entity_type="transaction",
        entity_id=tx.id,
        summary=f"Membatalkan transaksi {tx.invoice_number} (alasan: {reason or '-'})",
        metadata={"invoice_number": tx.invoice_number, "reason": reason},
        ip_address=ip_address,
    )

    db.commit()
    db.refresh(tx)
    return tx
