from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from pydantic import BaseModel
import secrets
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, get_current_user, get_tenant_seat_quota, require_billing_access, require_permission
from app.core.minio_client import minio_storage
from app.models.subscription import SubscriptionInvoice, SubscriptionPlan, TenantAddon
from app.schemas.auth import PlanSummary
from app.schemas.tenant_user import (
    AddonItemResponse,
    AddonPurchaseRequest,
    InvoiceItemResponse,
    SeatQuotaResponse,
    SubscriptionCurrentResponse,
    UpgradePlanRequest,
)
from app.services.audit_service import extract_client_ip, record_audit_log
from app.services.auth_service import build_media_proxy_url, validate_custom_subdomain
from app.services.seed import seed_core_data

router = APIRouter()

ADDON_UNIT_PRICE = Decimal("15000.00")


def _generate_sub_invoice_no() -> str:
    now = datetime.now(timezone.utc)
    return f"SUB-{now:%Y%m%d}-{secrets.token_hex(3).upper()}"


def _build_current_subscription_response(
    db: Session, tenant_id: uuid.UUID
) -> SubscriptionCurrentResponse:
    quota = get_tenant_seat_quota(db, tenant_id)
    now = datetime.now(timezone.utc)

    addons = db.execute(
        select(TenantAddon)
        .where(
            TenantAddon.tenant_id == tenant_id,
            TenantAddon.status == "active",
            TenantAddon.expires_at > now,
        )
        .order_by(TenantAddon.created_at.desc())
    ).scalars().all()

    invoices = db.execute(
        select(SubscriptionInvoice)
        .where(SubscriptionInvoice.tenant_id == tenant_id)
        .order_by(SubscriptionInvoice.created_at.desc())
        .limit(20)
    ).scalars().all()

    return SubscriptionCurrentResponse(
        plan_code=quota.plan.code,
        plan_name=quota.plan.name,
        monthly_price=float(quota.plan.monthly_price),
        status=quota.subscription.status,
        starts_at=quota.subscription.starts_at,
        ends_at=quota.subscription.ends_at,
        features=quota.plan.features or {},
        quota=SeatQuotaResponse(
            plan_code=quota.plan.code,
            plan_name=quota.plan.name,
            base_max_users=quota.base_max_users,
            addon_users=quota.addon_users,
            effective_max_users=quota.effective_max_users,
            active_users=quota.active_users,
            remaining_slots=quota.remaining_slots,
        ),
        addons=[
            AddonItemResponse(
                id=a.id,
                addon_type=a.addon_type,
                quantity=a.quantity,
                unit_price=float(a.unit_price),
                status=a.status,
                starts_at=a.starts_at,
                expires_at=a.expires_at,
            )
            for a in addons
        ],
        invoices=[
            InvoiceItemResponse(
                id=inv.id,
                invoice_number=inv.invoice_number,
                invoice_type=inv.invoice_type,
                amount=float(inv.amount),
                status=inv.status,
                payment_method=inv.payment_method,
                proof_object_key=inv.proof_object_key,
                proof_url=build_media_proxy_url(inv.proof_object_key),
                paid_at=inv.paid_at,
                created_at=inv.created_at,
            )
            for inv in invoices
        ],
    )


@router.get("/plans", response_model=list[PlanSummary])
def list_plans(db: Session = Depends(get_db)) -> list[PlanSummary]:
    plans = db.execute(
        select(SubscriptionPlan)
        .where(SubscriptionPlan.is_active.is_(True))
        .order_by(SubscriptionPlan.monthly_price.asc())
    ).scalars().all()
    if not plans:
        seed_core_data(db)
        plans = db.execute(
            select(SubscriptionPlan)
            .where(SubscriptionPlan.is_active.is_(True))
            .order_by(SubscriptionPlan.monthly_price.asc())
        ).scalars().all()

    return [
        PlanSummary(
            id=p.id,
            code=p.code,
            name=p.name,
            monthly_price=float(p.monthly_price),
            max_users=p.max_users,
            features=p.features or {},
        )
        for p in plans
    ]


@router.get("/current", response_model=SubscriptionCurrentResponse)
def get_current_subscription(
    ctx: CurrentUserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SubscriptionCurrentResponse:
    return _build_current_subscription_response(db, ctx.tenant.id)


@router.post("/addons", response_model=SubscriptionCurrentResponse, status_code=status.HTTP_201_CREATED)
def purchase_user_addon(
    payload: AddonPurchaseRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("billing.manage")),
    db: Session = Depends(get_db),
) -> SubscriptionCurrentResponse:
    if ctx.subscription.status == "trialing":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "TRIAL_CANNOT_BUY_ADDON",
                "message": "Tambah slot user tidak tersedia pada mode Free Trial. Silakan beli Paket Reguler atau Premium terlebih dahulu.",
            },
        )
    now = datetime.now(timezone.utc)
    expires_at = max(ctx.subscription.ends_at, now + timedelta(days=30))
    total_amount = ADDON_UNIT_PRICE * payload.quantity

    invoice_status = "paid" if payload.auto_activate else "pending"
    addon_status = "active" if payload.auto_activate else "pending"

    invoice = SubscriptionInvoice(
        tenant_id=ctx.tenant.id,
        subscription_id=ctx.subscription.id,
        invoice_number=_generate_sub_invoice_no(),
        invoice_type="addon",
        amount=total_amount,
        status=invoice_status,
        payment_method=payload.payment_method,
        paid_at=now if payload.auto_activate else None,
    )
    db.add(invoice)

    addon = TenantAddon(
        tenant_id=ctx.tenant.id,
        addon_type="extra_user",
        quantity=payload.quantity,
        unit_price=ADDON_UNIT_PRICE,
        status=addon_status,
        starts_at=now,
        expires_at=expires_at,
    )
    db.add(addon)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="subscription.addon",
        module="billing",
        entity_type="tenant_addon",
        summary=f"Membeli Add-On +{payload.quantity} user ({invoice.invoice_number})",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    return _build_current_subscription_response(db, ctx.tenant.id)


@router.post("/upgrade", response_model=SubscriptionCurrentResponse)
def upgrade_or_change_plan(
    payload: UpgradePlanRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_billing_access),
    db: Session = Depends(get_db),
) -> SubscriptionCurrentResponse:
    target_plan = db.execute(
        select(SubscriptionPlan).where(
            SubscriptionPlan.code == payload.target_plan_code,
            SubscriptionPlan.is_active.is_(True),
        )
    ).scalar_one_or_none()
    if not target_plan:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PLAN_NOT_FOUND", "message": "Paket tujuan tidak ditemukan."},
        )

    quota = get_tenant_seat_quota(db, ctx.tenant.id)
    new_effective = target_plan.max_users + quota.addon_users
    if quota.active_users > new_effective:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "ACTIVE_USERS_EXCEED_TARGET_PLAN",
                "message": (
                    f"User aktif saat ini ({quota.active_users}) melebihi batas paket tujuan ({new_effective}). "
                    "Nonaktifkan beberapa user terlebih dahulu."
                ),
            },
        )

    now = datetime.now(timezone.utc)
    if payload.desired_subdomain and payload.desired_subdomain.strip():
        clean_slug, sub_err = validate_custom_subdomain(
            db, payload.desired_subdomain, exclude_tenant_id=ctx.tenant.id
        )
        if sub_err:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT
                if "sudah digunakan" in sub_err
                else status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "INVALID_SUBDOMAIN", "message": sub_err},
            )
        ctx.tenant.slug = clean_slug
        db.add(ctx.tenant)

    total_amount = target_plan.monthly_price + (ADDON_UNIT_PRICE * payload.extra_users)
    invoice = SubscriptionInvoice(
        tenant_id=ctx.tenant.id,
        subscription_id=ctx.subscription.id,
        invoice_number=_generate_sub_invoice_no(),
        invoice_type="plan_upgrade" if target_plan.code == "premium" else "plan_renewal",
        amount=total_amount,
        status="paid" if payload.auto_activate else "pending",
        payment_method=payload.payment_method,
        paid_at=now if payload.auto_activate else None,
    )
    db.add(invoice)

    if payload.extra_users > 0:
        db.add(
            TenantAddon(
                tenant_id=ctx.tenant.id,
                addon_type="extra_user",
                quantity=payload.extra_users,
                unit_price=ADDON_UNIT_PRICE,
                status="active" if payload.auto_activate else "pending",
                starts_at=now,
                expires_at=now + timedelta(days=30),
            )
        )

    if payload.auto_activate:
        ctx.subscription.plan_id = target_plan.id
        ctx.subscription.status = "active"
        ctx.subscription.starts_at = now
        ctx.subscription.ends_at = now + timedelta(days=30)
        db.add(ctx.subscription)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="subscription.upgrade",
        module="billing",
        entity_type="subscription",
        entity_id=ctx.subscription.id,
        summary=f"Mengubah paket langganan ke {target_plan.name} ({invoice.invoice_number})",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    return _build_current_subscription_response(db, ctx.tenant.id)


@router.post("/invoices/{invoice_id}/proof", response_model=InvoiceItemResponse)
async def upload_invoice_proof(
    invoice_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    ctx: CurrentUserContext = Depends(require_billing_access),
    db: Session = Depends(get_db),
) -> InvoiceItemResponse:
    invoice = db.execute(
        select(SubscriptionInvoice).where(
            SubscriptionInvoice.id == invoice_id,
            SubscriptionInvoice.tenant_id == ctx.tenant.id,
        )
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "INVOICE_NOT_FOUND", "message": "Invoice tidak ditemukan."},
        )

    allowed = {"image/jpeg": ".jpg", "image/png": ".png", "application/pdf": ".pdf"}
    if file.content_type not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_FILE_TYPE", "message": "Bukti bayar harus JPG, PNG, atau PDF."},
        )

    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "FILE_TOO_LARGE", "message": "Ukuran maksimal 5 MB."},
        )

    ext = allowed[file.content_type] or Path(file.filename or "proof.jpg").suffix or ".jpg"
    object_key = f"{ctx.tenant.id}/invoices/{invoice.id}-proof{ext}"
    minio_storage.upload_bytes(object_key, data, content_type=file.content_type)

    invoice.proof_object_key = object_key
    if invoice.status in ("pending", "unpaid", "rejected"):
        invoice.status = "waiting_verification"
    db.add(invoice)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="subscription.invoice_proof",
        module="billing",
        entity_type="subscription_invoice",
        entity_id=invoice.id,
        summary=f"Mengunggah bukti bayar invoice {invoice.invoice_number}",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(invoice)

    return InvoiceItemResponse(
        id=invoice.id,
        invoice_number=invoice.invoice_number,
        invoice_type=invoice.invoice_type,
        amount=float(invoice.amount),
        status=invoice.status,
        payment_method=invoice.payment_method,
        proof_object_key=invoice.proof_object_key,
        proof_url=build_media_proxy_url(invoice.proof_object_key),
        paid_at=invoice.paid_at,
        created_at=invoice.created_at,
    )


@router.post("/submit-manual-payment", response_model=InvoiceItemResponse)
@router.post("/activate-initial", response_model=InvoiceItemResponse)
async def submit_manual_payment(
    request: Request,
    payment_method: str = Form(default="qris"),
    desired_subdomain: str | None = Form(default=None),
    file: UploadFile | None = File(default=None),
    ctx: CurrentUserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InvoiceItemResponse:
    """Submit transfer proof for initial/pending invoice. Keeps subscription locked until SuperAdmin approves."""
    if ctx.role.code not in ("owner", "superadmin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "FORBIDDEN", "message": "Hanya Pemilik Toko (Owner) yang dapat mengirim bukti pembayaran."},
        )

    if desired_subdomain and desired_subdomain.strip():
        clean_slug, sub_err = validate_custom_subdomain(
            db, desired_subdomain, exclude_tenant_id=ctx.tenant.id
        )
        if sub_err:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT
                if "sudah digunakan" in sub_err
                else status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "INVALID_SUBDOMAIN", "message": sub_err},
            )
        ctx.tenant.slug = clean_slug
        db.add(ctx.tenant)

    invoice = db.execute(
        select(SubscriptionInvoice)
        .where(
            SubscriptionInvoice.tenant_id == ctx.tenant.id,
            SubscriptionInvoice.status.in_(["unpaid", "pending", "rejected", "waiting_verification"]),
        )
        .order_by(SubscriptionInvoice.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "INVOICE_NOT_FOUND", "message": "Tidak ada tagihan yang menunggu pembayaran."},
        )

    if file is not None and file.filename:
        allowed = {"image/jpeg": ".jpg", "image/png": ".png", "application/pdf": ".pdf"}
        if file.content_type not in allowed:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_FILE_TYPE", "message": "Bukti transfer harus berformat JPG, PNG, atau PDF."},
            )
        data = await file.read()
        if len(data) > 5 * 1024 * 1024:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "FILE_TOO_LARGE", "message": "Ukuran bukti transfer maksimal 5 MB."},
            )
        ext = allowed[file.content_type] or Path(file.filename).suffix or ".jpg"
        object_key = f"{ctx.tenant.id}/invoices/{invoice.id}-proof{ext}"
        minio_storage.upload_bytes(object_key, data, content_type=file.content_type)
        invoice.proof_object_key = object_key

    invoice.payment_method = payment_method
    invoice.status = "waiting_verification"
    db.add(invoice)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="subscription.submit_manual_payment",
        module="billing",
        entity_type="subscription_invoice",
        entity_id=invoice.id,
        summary=f"Mengirim bukti pembayaran manual {invoice.invoice_number} (menunggu verifikasi Admin)",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(invoice)
    return InvoiceItemResponse(
        id=invoice.id,
        invoice_number=invoice.invoice_number,
        invoice_type=invoice.invoice_type,
        amount=float(invoice.amount),
        status=invoice.status,
        payment_method=invoice.payment_method,
        proof_object_key=invoice.proof_object_key,
        proof_url=build_media_proxy_url(invoice.proof_object_key),
        paid_at=invoice.paid_at,
        created_at=invoice.created_at,
    )
