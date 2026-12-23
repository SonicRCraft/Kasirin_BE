from decimal import Decimal
import re
from urllib.parse import quote
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.database import get_db
from app.core.deps import CurrentUserContext, require_permission
from app.models.auth import User
from app.models.pos import Transaction
from app.models.shift_kasbon import CashierShift, KasbonPayment, KasbonRecord
from app.schemas.shift_kasbon import (
    KasbonCreateRequest,
    KasbonPaymentCreateRequest,
    KasbonPaymentResponse,
    KasbonRecordResponse,
    KasbonSummaryResponse,
    KasbonWhatsappReminderResponse,
)
from app.services.audit_service import extract_client_ip, record_audit_log

router = APIRouter()


def _format_idr(val: Decimal | float) -> str:
    return f"Rp {int(round(float(val))):,}".replace(",", ".")


def _normalize_wa_phone(raw: str | None) -> str | None:
    if not raw:
        return None
    digits = re.sub(r"\D+", "", raw)
    if not digits:
        return None
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    elif digits.startswith("8"):
        digits = "62" + digits
    return digits


def _to_kasbon_response(
    record: KasbonRecord,
    creator_name: str,
    invoice_number: str | None,
    user_names: dict[uuid.UUID, str],
) -> KasbonRecordResponse:
    return KasbonRecordResponse(
        id=record.id,
        transaction_id=record.transaction_id,
        invoice_number=invoice_number,
        customer_name=record.customer_name,
        customer_phone=record.customer_phone,
        total_amount=float(record.total_amount),
        paid_amount=float(record.paid_amount),
        remaining_amount=float(record.remaining_amount),
        status=record.status,
        due_date=record.due_date,
        notes=record.notes,
        created_by=record.created_by,
        created_by_name=creator_name,
        created_at=record.created_at,
        updated_at=record.updated_at,
        payments=[
            KasbonPaymentResponse(
                id=p.id,
                amount=float(p.amount),
                payment_method=p.payment_method,
                received_by=p.received_by,
                received_by_name=user_names.get(p.received_by, "Kasir"),
                notes=p.notes,
                paid_at=p.paid_at,
            )
            for p in record.payments
        ],
    )


@router.get("", response_model=KasbonSummaryResponse)
def list_kasbon(
    status_filter: str = Query(default="all", alias="status"),
    search: str | None = Query(default=None),
    ctx: CurrentUserContext = Depends(require_permission("pos.view")),
    db: Session = Depends(get_db),
) -> KasbonSummaryResponse:
    all_tenant_rows = db.execute(
        select(KasbonRecord).where(
            KasbonRecord.tenant_id == ctx.tenant.id,
            KasbonRecord.status != "voided",
        )
    ).scalars().all()

    total_unpaid = Decimal("0.00")
    total_paid = Decimal("0.00")
    active_count = 0
    for r in all_tenant_rows:
        total_paid += Decimal(r.paid_amount)
        if r.status in ("unpaid", "partial"):
            total_unpaid += Decimal(r.remaining_amount)
            active_count += 1

    stmt = (
        select(KasbonRecord, User.full_name, Transaction.invoice_number)
        .join(User, KasbonRecord.created_by == User.id)
        .outerjoin(Transaction, KasbonRecord.transaction_id == Transaction.id)
        .options(selectinload(KasbonRecord.payments))
        .where(
            KasbonRecord.tenant_id == ctx.tenant.id,
            KasbonRecord.status != "voided",
        )
        .order_by(KasbonRecord.created_at.desc())
        .limit(200)
    )

    if status_filter == "open":
        stmt = stmt.where(KasbonRecord.status.in_(["unpaid", "partial"]))
    elif status_filter in ("unpaid", "partial", "paid"):
        stmt = stmt.where(KasbonRecord.status == status_filter)

    if search and search.strip():
        q = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                KasbonRecord.customer_name.ilike(q),
                KasbonRecord.customer_phone.ilike(q),
            )
        )

    rows = db.execute(stmt).all()

    receiver_ids = {
        p.received_by
        for record, _, _ in rows
        for p in record.payments
    }
    user_names: dict[uuid.UUID, str] = {}
    if receiver_ids:
        urows = db.execute(select(User.id, User.full_name).where(User.id.in_(receiver_ids))).all()
        user_names = {uid: uname for uid, uname in urows}

    return KasbonSummaryResponse(
        total_unpaid_amount=float(total_unpaid),
        active_kasbon_count=active_count,
        total_paid_amount=float(total_paid),
        items=[
            _to_kasbon_response(record, creator_name, inv_no, user_names)
            for record, creator_name, inv_no in rows
        ],
    )


@router.post("", response_model=KasbonRecordResponse, status_code=status.HTTP_201_CREATED)
def create_kasbon(
    payload: KasbonCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("pos.create")),
    db: Session = Depends(get_db),
) -> KasbonRecordResponse:
    if payload.paid_amount > payload.total_amount:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "INVALID_PAID_AMOUNT",
                "message": "Uang muka tidak boleh melebihi total tagihan kasbon.",
            },
        )

    remaining = payload.total_amount - payload.paid_amount
    if remaining == Decimal("0.00"):
        k_status = "paid"
    elif payload.paid_amount > Decimal("0.00"):
        k_status = "partial"
    else:
        k_status = "unpaid"

    record = KasbonRecord(
        tenant_id=ctx.tenant.id,
        transaction_id=None,
        customer_name=payload.customer_name.strip(),
        customer_phone=payload.customer_phone.strip() if payload.customer_phone else None,
        total_amount=payload.total_amount,
        paid_amount=payload.paid_amount,
        remaining_amount=remaining,
        status=k_status,
        due_date=payload.due_date,
        notes=payload.notes,
        created_by=ctx.user.id,
    )
    db.add(record)
    db.flush()

    if payload.paid_amount > Decimal("0.00"):
        active_shift = db.execute(
            select(CashierShift)
            .where(
                CashierShift.tenant_id == ctx.tenant.id,
                CashierShift.cashier_id == ctx.user.id,
                CashierShift.status == "open",
            )
            .order_by(CashierShift.opened_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        db.add(
            KasbonPayment(
                tenant_id=ctx.tenant.id,
                kasbon_id=record.id,
                shift_id=active_shift.id if active_shift else None,
                amount=payload.paid_amount,
                payment_method="cash",
                received_by=ctx.user.id,
                notes="Uang muka kasbon manual",
            )
        )

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="kasbon.create",
        module="kasbon",
        entity_type="kasbon_record",
        entity_id=record.id,
        summary=f"Mencatat kasbon {record.customer_name} sebesar {_format_idr(record.total_amount)}",
        metadata={
            "customer_name": record.customer_name,
            "total_amount": float(record.total_amount),
            "remaining_amount": float(record.remaining_amount),
        },
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(record)
    return _to_kasbon_response(record, ctx.user.full_name, None, {ctx.user.id: ctx.user.full_name})


@router.post("/{kasbon_id}/pay", response_model=KasbonRecordResponse)
def pay_kasbon(
    kasbon_id: uuid.UUID,
    payload: KasbonPaymentCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("pos.create")),
    db: Session = Depends(get_db),
) -> KasbonRecordResponse:
    record = db.execute(
        select(KasbonRecord)
        .options(selectinload(KasbonRecord.payments))
        .where(KasbonRecord.id == kasbon_id, KasbonRecord.tenant_id == ctx.tenant.id)
    ).scalar_one_or_none()
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "KASBON_NOT_FOUND", "message": "Data kasbon tidak ditemukan."},
        )
    if record.status in ("paid", "voided"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "KASBON_CLOSED", "message": "Kasbon ini sudah lunas atau dibatalkan."},
        )
    if payload.amount > Decimal(record.remaining_amount):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "OVERPAYMENT",
                "message": f"Nominal bayar melebihi sisa kasbon ({_format_idr(record.remaining_amount)}).",
            },
        )

    active_shift = db.execute(
        select(CashierShift)
        .where(
            CashierShift.tenant_id == ctx.tenant.id,
            CashierShift.cashier_id == ctx.user.id,
            CashierShift.status == "open",
        )
        .order_by(CashierShift.opened_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    payment = KasbonPayment(
        tenant_id=ctx.tenant.id,
        kasbon_id=record.id,
        shift_id=active_shift.id if active_shift else None,
        amount=payload.amount,
        payment_method=payload.payment_method,
        received_by=ctx.user.id,
        notes=payload.notes,
    )
    db.add(payment)

    new_paid = Decimal(record.paid_amount) + payload.amount
    new_remaining = max(Decimal("0.00"), Decimal(record.total_amount) - new_paid)
    record.paid_amount = new_paid
    record.remaining_amount = new_remaining
    record.status = "paid" if new_remaining == Decimal("0.00") else "partial"
    db.add(record)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="kasbon.pay",
        module="kasbon",
        entity_type="kasbon_record",
        entity_id=record.id,
        summary=(
            f"Menerima pembayaran kasbon {record.customer_name} sebesar {_format_idr(payload.amount)} "
            f"({payload.payment_method.upper()}), sisa {_format_idr(new_remaining)}"
        ),
        metadata={
            "amount": float(payload.amount),
            "payment_method": payload.payment_method,
            "remaining_amount": float(new_remaining),
        },
        ip_address=extract_client_ip(request),
    )

    db.commit()

    row = db.execute(
        select(KasbonRecord, User.full_name, Transaction.invoice_number)
        .join(User, KasbonRecord.created_by == User.id)
        .outerjoin(Transaction, KasbonRecord.transaction_id == Transaction.id)
        .options(selectinload(KasbonRecord.payments))
        .where(KasbonRecord.id == record.id)
    ).first()
    assert row is not None
    refreshed, creator_name, inv_no = row
    receiver_ids = {p.received_by for p in refreshed.payments}
    urows = db.execute(select(User.id, User.full_name).where(User.id.in_(receiver_ids))).all()
    user_names = {uid: uname for uid, uname in urows}
    return _to_kasbon_response(refreshed, creator_name, inv_no, user_names)


@router.get("/{kasbon_id}/whatsapp-reminder", response_model=KasbonWhatsappReminderResponse)
def get_whatsapp_reminder(
    kasbon_id: uuid.UUID,
    ctx: CurrentUserContext = Depends(require_permission("pos.view")),
    db: Session = Depends(get_db),
) -> KasbonWhatsappReminderResponse:
    row = db.execute(
        select(KasbonRecord, Transaction.invoice_number)
        .outerjoin(Transaction, KasbonRecord.transaction_id == Transaction.id)
        .where(KasbonRecord.id == kasbon_id, KasbonRecord.tenant_id == ctx.tenant.id)
    ).first()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "KASBON_NOT_FOUND", "message": "Data kasbon tidak ditemukan."},
        )

    record, inv_no = row
    phone = _normalize_wa_phone(record.customer_phone)
    lines = [
        f"Halo Kak *{record.customer_name}*,",
        f"Kami dari *{ctx.tenant.tenant_name}* ingin mengingatkan catatan kasbon/belanja Anda:",
    ]
    if inv_no:
        lines.append(f"- No. Nota: {inv_no}")
    lines.append(f"- Total Belanja: {_format_idr(record.total_amount)}")
    if float(record.paid_amount) > 0:
        lines.append(f"- Sudah Dibayar: {_format_idr(record.paid_amount)}")
    lines.append(f"- *Sisa Tagihan: {_format_idr(record.remaining_amount)}*")
    if record.due_date:
        lines.append(f"- Jatuh Tempo: {record.due_date.strftime('%d/%m/%Y')}")
    lines.append("")
    lines.append("Mohon konfirmasinya jika sudah melakukan pembayaran. Terima kasih banyak!")

    msg = "\n".join(lines)
    encoded = quote(msg)
    wa_url = f"https://wa.me/{phone}?text={encoded}" if phone else f"https://wa.me/?text={encoded}"

    return KasbonWhatsappReminderResponse(
        whatsapp_url=wa_url,
        message_text=msg,
        phone_normalized=phone,
    )
