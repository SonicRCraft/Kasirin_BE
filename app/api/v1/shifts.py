from datetime import datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, require_permission
from app.models.auth import User
from app.models.pos import Transaction
from app.models.shift_kasbon import CashierShift, KasbonPayment
from app.schemas.shift_kasbon import ShiftCloseRequest, ShiftOpenRequest, ShiftResponse
from app.services.audit_service import extract_client_ip, record_audit_log

router = APIRouter()


def _to_shift_response(
    shift: CashierShift,
    cashier_name: str,
    hide_expected: bool = False,
    live_tx_count: int | None = None,
) -> ShiftResponse:
    return ShiftResponse(
        id=shift.id,
        cashier_id=shift.cashier_id,
        cashier_name=cashier_name,
        status=shift.status,
        opening_cash=float(shift.opening_cash),
        expected_cash=None if hide_expected else (float(shift.expected_cash) if shift.expected_cash is not None else None),
        closing_cash_actual=float(shift.closing_cash_actual) if shift.closing_cash_actual is not None else None,
        cash_difference=float(shift.cash_difference) if shift.cash_difference is not None else None,
        total_cash_sales=0.0 if hide_expected else float(shift.total_cash_sales),
        total_non_cash_sales=0.0 if hide_expected else float(shift.total_non_cash_sales),
        total_kasbon_sales=0.0 if hide_expected else float(shift.total_kasbon_sales),
        total_kasbon_cash_collected=0.0 if hide_expected else float(shift.total_kasbon_cash_collected),
        transaction_count=live_tx_count if live_tx_count is not None else shift.transaction_count,
        notes=shift.notes,
        opened_at=shift.opened_at,
        closed_at=shift.closed_at,
    )


@router.get("/current", response_model=ShiftResponse | None)
def get_current_shift(
    ctx: CurrentUserContext = Depends(require_permission("pos.create")),
    db: Session = Depends(get_db),
) -> ShiftResponse | None:
    """Return active open shift for current cashier (expected cash hidden for Blind Close)."""
    shift = db.execute(
        select(CashierShift)
        .where(
            CashierShift.tenant_id == ctx.tenant.id,
            CashierShift.cashier_id == ctx.user.id,
            CashierShift.status == "open",
        )
        .order_by(CashierShift.opened_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if not shift:
        return None

    live_tx_count = db.execute(
        select(func.count(Transaction.id)).where(
            Transaction.tenant_id == ctx.tenant.id,
            Transaction.shift_id == shift.id,
            Transaction.status == "paid",
        )
    ).scalar_one()

    return _to_shift_response(
        shift,
        ctx.user.full_name,
        hide_expected=True,
        live_tx_count=int(live_tx_count or 0),
    )


@router.post("/open", response_model=ShiftResponse, status_code=status.HTTP_201_CREATED)
def open_shift(
    payload: ShiftOpenRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("pos.create")),
    db: Session = Depends(get_db),
) -> ShiftResponse:
    existing = db.execute(
        select(CashierShift).where(
            CashierShift.tenant_id == ctx.tenant.id,
            CashierShift.cashier_id == ctx.user.id,
            CashierShift.status == "open",
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "SHIFT_ALREADY_OPEN",
                "message": "Anda masih memiliki shift kasir yang sedang aktif. Tutup shift terlebih dahulu.",
            },
        )

    shift = CashierShift(
        tenant_id=ctx.tenant.id,
        cashier_id=ctx.user.id,
        status="open",
        opening_cash=payload.opening_cash,
        notes=payload.notes,
    )
    db.add(shift)
    db.flush()

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="shift.open",
        module="shifts",
        entity_type="cashier_shift",
        entity_id=shift.id,
        summary=f"Membuka shift kasir dengan modal awal laci Rp {int(payload.opening_cash):,}",
        metadata={"opening_cash": float(payload.opening_cash)},
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(shift)
    return _to_shift_response(shift, ctx.user.full_name, hide_expected=True, live_tx_count=0)


@router.post("/close", response_model=ShiftResponse)
def close_shift(
    payload: ShiftCloseRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("pos.create")),
    db: Session = Depends(get_db),
) -> ShiftResponse:
    """Blind close current shift: compute expected cash, variance, and lock shift."""
    shift = db.execute(
        select(CashierShift)
        .where(
            CashierShift.tenant_id == ctx.tenant.id,
            CashierShift.cashier_id == ctx.user.id,
            CashierShift.status == "open",
        )
        .order_by(CashierShift.opened_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if not shift:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "NO_OPEN_SHIFT",
                "message": "Tidak ada shift kasir yang sedang aktif untuk ditutup.",
            },
        )

    txs = db.execute(
        select(Transaction).where(
            Transaction.tenant_id == ctx.tenant.id,
            Transaction.shift_id == shift.id,
            Transaction.status == "paid",
        )
    ).scalars().all()

    total_cash_sales = Decimal("0.00")
    total_non_cash_sales = Decimal("0.00")
    total_kasbon_sales = Decimal("0.00")
    for tx in txs:
        amt = Decimal(tx.total_amount)
        if tx.payment_method == "cash":
            total_cash_sales += amt
        elif tx.payment_method in ("qris", "transfer"):
            total_non_cash_sales += amt
        elif tx.payment_method == "kasbon":
            total_kasbon_sales += amt

    kasbon_cash_sum = db.execute(
        select(func.coalesce(func.sum(KasbonPayment.amount), 0)).where(
            KasbonPayment.tenant_id == ctx.tenant.id,
            KasbonPayment.shift_id == shift.id,
            KasbonPayment.payment_method == "cash",
        )
    ).scalar_one()
    total_kasbon_cash_collected = Decimal(kasbon_cash_sum or 0)

    expected_cash = Decimal(shift.opening_cash) + total_cash_sales + total_kasbon_cash_collected
    cash_difference = payload.closing_cash_actual - expected_cash

    shift.total_cash_sales = total_cash_sales
    shift.total_non_cash_sales = total_non_cash_sales
    shift.total_kasbon_sales = total_kasbon_sales
    shift.total_kasbon_cash_collected = total_kasbon_cash_collected
    shift.transaction_count = len(txs)
    shift.expected_cash = expected_cash
    shift.closing_cash_actual = payload.closing_cash_actual
    shift.cash_difference = cash_difference
    shift.status = "closed"
    shift.closed_at = datetime.now(timezone.utc)
    if payload.notes:
        shift.notes = f"{shift.notes} | {payload.notes}" if shift.notes else payload.notes

    diff_int = int(cash_difference)
    diff_label = "Pas" if diff_int == 0 else (f"+Rp {diff_int:,}" if diff_int > 0 else f"-Rp {abs(diff_int):,}")

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="shift.close",
        module="shifts",
        entity_type="cashier_shift",
        entity_id=shift.id,
        summary=(
            f"Menutup shift kasir (Blind Close): ekspektasi Rp {int(expected_cash):,}, "
            f"fisik Rp {int(payload.closing_cash_actual):,}, selisih {diff_label}"
        ),
        metadata={
            "opening_cash": float(shift.opening_cash),
            "expected_cash": float(expected_cash),
            "closing_cash_actual": float(payload.closing_cash_actual),
            "cash_difference": float(cash_difference),
            "transaction_count": len(txs),
        },
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(shift)
    return _to_shift_response(shift, ctx.user.full_name, hide_expected=False)


@router.get("/history", response_model=list[ShiftResponse])
def list_shift_history(
    limit: int = Query(default=50, ge=1, le=200),
    ctx: CurrentUserContext = Depends(require_permission("pos.view")),
    db: Session = Depends(get_db),
) -> list[ShiftResponse]:
    stmt = (
        select(CashierShift, User.full_name)
        .join(User, CashierShift.cashier_id == User.id)
        .where(CashierShift.tenant_id == ctx.tenant.id)
        .order_by(CashierShift.opened_at.desc())
        .limit(limit)
    )
    if ctx.role.code not in ("owner", "superadmin"):
        stmt = stmt.where(CashierShift.cashier_id == ctx.user.id)

    rows = db.execute(stmt).all()
    return [
        _to_shift_response(
            shift,
            cashier_name,
            hide_expected=(shift.status == "open"),
        )
        for shift, cashier_name in rows
    ]
