import hashlib
import hmac
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import CurrentUserContext, require_permission
from app.core.minio_client import minio_storage
from app.models.auth import User
from app.models.pos import Transaction, TransactionItem
from app.schemas.pos import (
    CheckoutRequest,
    OfflineSyncItemResult,
    OfflineSyncRequest,
    OfflineSyncResponse,
    ReceiptUrlResponse,
    TransactionItemResponse,
    TransactionResponse,
    VoidTransactionRequest,
)
from app.services.audit_service import extract_client_ip
from app.services.pos_service import process_pos_checkout, void_pos_transaction
from app.services.receipt_pdf import store_receipt_pdf_to_minio

router = APIRouter()


def sign_media_key(object_key: str, expires_in_seconds: int = 86400) -> str:
    """Create a short HMAC signature query string for secure private media proxy access."""
    exp = int(time.time()) + expires_in_seconds
    msg = f"{object_key}:{exp}".encode("utf-8")
    sig = hmac.new(settings.effective_media_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{settings.API_V1_PREFIX}/media/object?key={object_key}&exp={exp}&sig={sig}"


def _to_tx_response(
    tx: Transaction,
    items: list[TransactionItem],
    cashier_name: str,
) -> TransactionResponse:
    proxy_url = sign_media_key(tx.receipt_object_key) if tx.receipt_object_key else None
    return TransactionResponse(
        id=tx.id,
        invoice_number=tx.invoice_number,
        client_tx_id=tx.client_tx_id,
        cashier_id=tx.cashier_id,
        cashier_name=cashier_name,
        shift_id=tx.shift_id,
        subtotal=float(tx.subtotal),
        discount_amount=float(tx.discount_amount),
        tax_amount=float(tx.tax_amount),
        total_amount=float(tx.total_amount),
        amount_paid=float(tx.amount_paid),
        change_amount=float(tx.change_amount),
        payment_method=tx.payment_method,
        status=tx.status,
        receipt_object_key=tx.receipt_object_key,
        receipt_proxy_url=proxy_url,
        notes=tx.notes,
        transacted_at=tx.transacted_at,
        voided_at=tx.voided_at,
        items=[
            TransactionItemResponse(
                id=i.id,
                product_id=i.product_id,
                product_name_snapshot=i.product_name_snapshot,
                unit_snapshot=i.unit_snapshot,
                qty=i.qty,
                unit_price=float(i.unit_price),
                discount_amount=float(i.discount_amount),
                line_total=float(i.line_total),
            )
            for i in items
        ],
    )


@router.post("/transactions", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
def checkout(
    payload: CheckoutRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("pos.create")),
    db: Session = Depends(get_db),
) -> TransactionResponse:
    tx, items, _ = process_pos_checkout(
        db,
        ctx.tenant,
        ctx.user,
        ctx.role.code,
        payload,
        is_premium=(ctx.plan.code == "premium"),
        ip_address=extract_client_ip(request),
        is_offline_sync=False,
    )
    return _to_tx_response(tx, items, ctx.user.full_name)


@router.post("/transactions/sync", response_model=OfflineSyncResponse)
def sync_offline_transactions(
    payload: OfflineSyncRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("pos.create")),
    db: Session = Depends(get_db),
) -> OfflineSyncResponse:
    """Batch-sync queued offline POS transactions idempotently by client_tx_id."""
    results: list[OfflineSyncItemResult] = []
    synced_count = 0
    already_synced_count = 0
    failed_count = 0
    ip_addr = extract_client_ip(request)
    is_premium = ctx.plan.code == "premium"

    for tx_payload in payload.transactions:
        try:
            tx, items, already_existed = process_pos_checkout(
                db,
                ctx.tenant,
                ctx.user,
                ctx.role.code,
                tx_payload,
                is_premium=is_premium,
                ip_address=ip_addr,
                is_offline_sync=True,
            )
            tx_resp = _to_tx_response(tx, items, ctx.user.full_name)
            if already_existed:
                already_synced_count += 1
                results.append(
                    OfflineSyncItemResult(
                        client_tx_id=tx_payload.client_tx_id,
                        status="already_synced",
                        transaction=tx_resp,
                    )
                )
            else:
                synced_count += 1
                results.append(
                    OfflineSyncItemResult(
                        client_tx_id=tx_payload.client_tx_id,
                        status="synced",
                        transaction=tx_resp,
                    )
                )
        except HTTPException as exc:
            db.rollback()
            failed_count += 1
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            results.append(
                OfflineSyncItemResult(
                    client_tx_id=tx_payload.client_tx_id,
                    status="failed",
                    error_code=detail.get("code", "SYNC_ERROR"),
                    error_message=detail.get("message", "Gagal menyinkronkan transaksi."),
                )
            )
        except Exception as exc:
            db.rollback()
            failed_count += 1
            results.append(
                OfflineSyncItemResult(
                    client_tx_id=tx_payload.client_tx_id,
                    status="failed",
                    error_code="UNEXPECTED_ERROR",
                    error_message=str(exc),
                )
            )

    return OfflineSyncResponse(
        synced_count=synced_count,
        already_synced_count=already_synced_count,
        failed_count=failed_count,
        results=results,
    )


@router.get("/transactions", response_model=list[TransactionResponse])
def list_transactions(
    search: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    ctx: CurrentUserContext = Depends(require_permission("pos.view")),
    db: Session = Depends(get_db),
) -> list[TransactionResponse]:
    stmt = (
        select(Transaction, User.full_name)
        .join(User, Transaction.cashier_id == User.id)
        .options(selectinload(Transaction.items))
        .where(Transaction.tenant_id == ctx.tenant.id)
        .order_by(Transaction.transacted_at.desc())
        .limit(limit)
    )
    if search:
        stmt = stmt.where(Transaction.invoice_number.ilike(f"%{search.strip()}%"))

    rows = db.execute(stmt).all()
    return [_to_tx_response(tx, list(tx.items), cashier_name) for tx, cashier_name in rows]


@router.get("/transactions/{tx_id}", response_model=TransactionResponse)
def get_transaction(
    tx_id: uuid.UUID,
    ctx: CurrentUserContext = Depends(require_permission("pos.view")),
    db: Session = Depends(get_db),
) -> TransactionResponse:
    row = db.execute(
        select(Transaction, User.full_name)
        .join(User, Transaction.cashier_id == User.id)
        .options(selectinload(Transaction.items))
        .where(Transaction.id == tx_id, Transaction.tenant_id == ctx.tenant.id)
    ).first()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "TRANSACTION_NOT_FOUND", "message": "Transaksi tidak ditemukan."},
        )
    tx, cashier_name = row
    return _to_tx_response(tx, list(tx.items), cashier_name)


@router.post("/transactions/{tx_id}/void", response_model=TransactionResponse)
def void_transaction(
    tx_id: uuid.UUID,
    payload: VoidTransactionRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("pos.void")),
    db: Session = Depends(get_db),
) -> TransactionResponse:
    tx = void_pos_transaction(
        db,
        ctx.tenant.id,
        tx_id,
        ctx.user,
        ctx.role.code,
        payload.reason,
        is_premium=(ctx.plan.code == "premium"),
        ip_address=extract_client_ip(request),
    )
    row = db.execute(
        select(Transaction, User.full_name)
        .join(User, Transaction.cashier_id == User.id)
        .options(selectinload(Transaction.items))
        .where(Transaction.id == tx.id)
    ).first()
    assert row is not None
    t, cashier_name = row
    return _to_tx_response(t, list(t.items), cashier_name)


@router.get("/transactions/{tx_id}/receipt-url", response_model=ReceiptUrlResponse)
def get_receipt_url(
    tx_id: uuid.UUID,
    ctx: CurrentUserContext = Depends(require_permission("pos.view")),
    db: Session = Depends(get_db),
) -> ReceiptUrlResponse:
    row = db.execute(
        select(Transaction, User.full_name)
        .join(User, Transaction.cashier_id == User.id)
        .options(selectinload(Transaction.items))
        .where(Transaction.id == tx_id, Transaction.tenant_id == ctx.tenant.id)
    ).first()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "TRANSACTION_NOT_FOUND", "message": "Transaksi tidak ditemukan."},
        )

    tx, cashier_name = row
    if not tx.receipt_object_key or not minio_storage.object_exists(tx.receipt_object_key):
        tx.receipt_object_key = store_receipt_pdf_to_minio(
            ctx.tenant, tx, list(tx.items), cashier_name
        )
        db.add(tx)
        db.commit()
        db.refresh(tx)

    presigned_url = minio_storage.get_presigned_url(tx.receipt_object_key, expires_hours=24)
    proxy_url = sign_media_key(tx.receipt_object_key, expires_in_seconds=86400)
    total_fmt = f"Rp {int(round(float(tx.total_amount))):,}".replace(",", ".")
    wa_text = (
        f"Struk Belanja *{ctx.tenant.tenant_name}*\n"
        f"No: {tx.invoice_number}\n"
        f"Total: {total_fmt}\n"
        f"Unduh Struk PDF: {presigned_url}"
    )

    return ReceiptUrlResponse(
        invoice_number=tx.invoice_number,
        receipt_object_key=tx.receipt_object_key,
        presigned_url=presigned_url,
        proxy_url=proxy_url,
        whatsapp_share_text=wa_text,
    )
