from datetime import datetime, timedelta, timezone
from typing import Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.pos import sign_media_key
from app.core.database import get_db
from app.core.deps import CurrentUserContext, get_tenant_seat_quota, require_superadmin
from app.models.auth import Role, Tenant, User
from app.models.subscription import SubscriptionInvoice, SubscriptionPlan, TenantAddon, TenantSubscription
from app.services.audit_service import extract_client_ip, record_audit_log

router = APIRouter()


class TenantManageRequest(BaseModel):
    action: Literal["extend", "toggle_active"]
    plan_code: Literal["biasa", "premium"] | None = None
    days: int = Field(default=30, ge=1, le=3650)


class RejectInvoiceRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=255)


@router.get("/overview")
def admin_overview(
    ctx: CurrentUserContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
) -> dict:
    """Platform-wide KPI summary for KiosHub SuperAdmin."""
    now = datetime.now(timezone.utc)

    tenants = db.execute(
        select(Tenant).where(Tenant.slug != "kioshub-admin", Tenant.deleted_at.is_(None))
    ).scalars().all()

    subs = db.execute(
        select(TenantSubscription)
        .join(Tenant, TenantSubscription.tenant_id == Tenant.id)
        .where(Tenant.slug != "kioshub-admin")
        .order_by(TenantSubscription.created_at.desc())
    ).scalars().all()

    latest_sub_by_tenant: dict[uuid.UUID, TenantSubscription] = {}
    for s in subs:
        if s.tenant_id not in latest_sub_by_tenant:
            latest_sub_by_tenant[s.tenant_id] = s

    active_count = 0
    trial_count = 0
    pending_count = 0
    for t in tenants:
        s = latest_sub_by_tenant.get(t.id)
        if not s:
            continue
        ends_at = s.ends_at if s.ends_at.tzinfo else s.ends_at.replace(tzinfo=timezone.utc)
        if s.status == "active" and ends_at > now:
            active_count += 1
        elif s.status == "trialing" and ends_at > now:
            trial_count += 1
        elif s.status == "pending_payment":
            pending_count += 1

    waiting_invoices = db.execute(
        select(func.count(SubscriptionInvoice.id)).where(
            SubscriptionInvoice.status.in_(["waiting_verification", "pending", "unpaid"])
        )
    ).scalar_one()

    total_revenue = db.execute(
        select(func.coalesce(func.sum(SubscriptionInvoice.amount), 0)).where(
            SubscriptionInvoice.status == "paid"
        )
    ).scalar_one()

    return {
        "total_tenants": len(tenants),
        "active_tenants": active_count,
        "trial_tenants": trial_count,
        "pending_payment_tenants": pending_count,
        "waiting_invoices": int(waiting_invoices or 0),
        "total_revenue_paid": float(total_revenue or 0),
    }


@router.get("/tenants")
def admin_list_tenants(
    ctx: CurrentUserContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
) -> list[dict]:
    """List all customer stores with subscription status and seat usage."""
    tenants = db.execute(
        select(Tenant)
        .where(Tenant.slug != "kioshub-admin", Tenant.deleted_at.is_(None))
        .order_by(Tenant.created_at.desc())
    ).scalars().all()

    items: list[dict] = []
    for t in tenants:
        owner_row = db.execute(
            select(User)
            .join(Role, User.role_id == Role.id)
            .where(User.tenant_id == t.id, Role.code == "owner", User.deleted_at.is_(None))
            .limit(1)
        ).scalar_one_or_none()

        try:
            quota = get_tenant_seat_quota(db, t.id)
            plan_code = quota.plan.code
            plan_name = quota.plan.name
            sub_status = quota.subscription.status
            ends_at = quota.subscription.ends_at
            active_users = quota.active_users
            effective_max = quota.effective_max_users
        except HTTPException:
            plan_code = "-"
            plan_name = "-"
            sub_status = "none"
            ends_at = None
            active_users = 0
            effective_max = 0

        items.append(
            {
                "id": str(t.id),
                "tenant_name": t.tenant_name,
                "slug": t.slug,
                "business_type": t.business_type,
                "phone": t.phone,
                "is_active": t.is_active,
                "owner_name": owner_row.full_name if owner_row else "-",
                "owner_email": owner_row.email if owner_row else "-",
                "plan_code": plan_code,
                "plan_name": plan_name,
                "subscription_status": sub_status,
                "ends_at": ends_at.isoformat() if ends_at else None,
                "active_users": active_users,
                "effective_max_users": effective_max,
                "created_at": t.created_at.isoformat(),
            }
        )
    return items


@router.post("/tenants/{tenant_id}/manage")
def admin_manage_tenant(
    tenant_id: uuid.UUID,
    payload: TenantManageRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
) -> dict:
    """Manually extend/upgrade a tenant subscription or toggle store active state."""
    tenant = db.execute(
        select(Tenant).where(Tenant.id == tenant_id, Tenant.slug != "kioshub-admin")
    ).scalar_one_or_none()
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "TENANT_NOT_FOUND", "message": "Toko tidak ditemukan."},
        )

    now = datetime.now(timezone.utc)
    if payload.action == "toggle_active":
        tenant.is_active = not tenant.is_active
        db.add(tenant)
        record_audit_log(
            db,
            tenant_id=tenant.id,
            actor_id=ctx.user.id,
            actor_name=ctx.user.full_name,
            actor_role=ctx.role.code,
            action="admin.tenant_toggle",
            module="admin",
            entity_type="tenant",
            entity_id=tenant.id,
            summary=f"Admin mengubah status toko '{tenant.tenant_name}' menjadi {'Aktif' if tenant.is_active else 'Nonaktif'}",
            ip_address=extract_client_ip(request),
        )
        db.commit()
        return {"ok": True, "is_active": tenant.is_active}

    sub = db.execute(
        select(TenantSubscription)
        .where(TenantSubscription.tenant_id == tenant.id)
        .order_by(TenantSubscription.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "SUB_NOT_FOUND", "message": "Langganan toko tidak ditemukan."},
        )

    if payload.plan_code:
        target_plan = db.execute(
            select(SubscriptionPlan).where(SubscriptionPlan.code == payload.plan_code)
        ).scalar_one_or_none()
        if target_plan:
            sub.plan_id = target_plan.id

    current_end = sub.ends_at if sub.ends_at.tzinfo else sub.ends_at.replace(tzinfo=timezone.utc)
    base_time = max(now, current_end)
    sub.status = "active"
    sub.starts_at = now
    sub.ends_at = base_time + timedelta(days=payload.days)
    db.add(sub)

    record_audit_log(
        db,
        tenant_id=tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="admin.tenant_extend",
        module="admin",
        entity_type="tenant_subscription",
        entity_id=sub.id,
        summary=f"Admin mengaktifkan/memperpanjang toko '{tenant.tenant_name}' +{payload.days} hari",
        ip_address=extract_client_ip(request),
    )
    db.commit()
    return {"ok": True, "ends_at": sub.ends_at.isoformat()}


@router.get("/invoices")
def admin_list_invoices(
    status_filter: str = Query(default="waiting"),
    ctx: CurrentUserContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
) -> list[dict]:
    """List tenant invoices for manual payment verification."""
    stmt = (
        select(SubscriptionInvoice, Tenant, TenantSubscription, SubscriptionPlan)
        .join(Tenant, SubscriptionInvoice.tenant_id == Tenant.id)
        .outerjoin(TenantSubscription, SubscriptionInvoice.subscription_id == TenantSubscription.id)
        .outerjoin(SubscriptionPlan, TenantSubscription.plan_id == SubscriptionPlan.id)
        .where(Tenant.slug != "kioshub-admin")
        .order_by(SubscriptionInvoice.created_at.desc())
        .limit(100)
    )
    if status_filter == "waiting":
        stmt = stmt.where(
            SubscriptionInvoice.status.in_(["waiting_verification", "pending", "unpaid"])
        )
    elif status_filter in ("paid", "rejected"):
        stmt = stmt.where(SubscriptionInvoice.status == status_filter)

    rows = db.execute(stmt).all()
    results: list[dict] = []
    for inv, tenant, _sub, plan in rows:
        signed_proof = sign_media_key(inv.proof_object_key) if inv.proof_object_key else None
        results.append(
            {
                "id": str(inv.id),
                "invoice_number": inv.invoice_number,
                "invoice_type": inv.invoice_type,
                "amount": float(inv.amount),
                "status": inv.status,
                "payment_method": inv.payment_method,
                "proof_object_key": inv.proof_object_key,
                "proof_url": signed_proof,
                "paid_at": inv.paid_at.isoformat() if inv.paid_at else None,
                "created_at": inv.created_at.isoformat(),
                "tenant_id": str(tenant.id),
                "tenant_name": tenant.tenant_name,
                "tenant_slug": tenant.slug,
                "plan_name": plan.name if plan else "-",
            }
        )
    return results


@router.post("/invoices/{invoice_id}/approve")
def admin_approve_invoice(
    invoice_id: uuid.UUID,
    request: Request,
    ctx: CurrentUserContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
) -> dict:
    """Approve manual transfer proof and activate tenant subscription & pending user addons."""
    invoice = db.execute(
        select(SubscriptionInvoice).where(SubscriptionInvoice.id == invoice_id)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "INVOICE_NOT_FOUND", "message": "Invoice tidak ditemukan."},
        )

    if invoice.status == "paid":
        return {"ok": True, "message": "Invoice sudah berstatus lunas."}

    now = datetime.now(timezone.utc)
    invoice.status = "paid"
    invoice.paid_at = now
    db.add(invoice)

    sub = db.execute(
        select(TenantSubscription)
        .where(TenantSubscription.id == invoice.subscription_id)
        .limit(1)
    ).scalar_one_or_none()
    if not sub:
        sub = db.execute(
            select(TenantSubscription)
            .where(TenantSubscription.tenant_id == invoice.tenant_id)
            .order_by(TenantSubscription.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()

    if sub:
        if invoice.invoice_type in ("initial_plan", "plan_upgrade", "plan_renewal"):
            if invoice.invoice_type == "plan_upgrade":
                prem = db.execute(
                    select(SubscriptionPlan).where(SubscriptionPlan.code == "premium")
                ).scalar_one_or_none()
                if prem:
                    sub.plan_id = prem.id
            elif invoice.invoice_type == "plan_renewal":
                reg = db.execute(
                    select(SubscriptionPlan).where(SubscriptionPlan.code == "biasa")
                ).scalar_one_or_none()
                if reg:
                    sub.plan_id = reg.id
            sub.status = "active"
            sub.starts_at = now
            current_end = sub.ends_at if sub.ends_at.tzinfo else sub.ends_at.replace(tzinfo=timezone.utc)
            sub.ends_at = max(now, current_end) + timedelta(days=30)
            db.add(sub)

        addon_exp = max(
            sub.ends_at if sub.ends_at.tzinfo else sub.ends_at.replace(tzinfo=timezone.utc),
            now + timedelta(days=30),
        )
    else:
        addon_exp = now + timedelta(days=30)

    pending_addons = db.execute(
        select(TenantAddon).where(
            TenantAddon.tenant_id == invoice.tenant_id,
            TenantAddon.status == "pending",
        )
    ).scalars().all()
    for addon in pending_addons:
        addon.status = "active"
        addon.starts_at = now
        addon.expires_at = addon_exp
        db.add(addon)

    record_audit_log(
        db,
        tenant_id=invoice.tenant_id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="admin.invoice_approve",
        module="admin",
        entity_type="subscription_invoice",
        entity_id=invoice.id,
        summary=f"Admin menyetujui pembayaran {invoice.invoice_number} (Rp {int(invoice.amount):,})",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    return {"ok": True, "message": f"Pembayaran {invoice.invoice_number} disetujui & paket diaktifkan."}


@router.post("/invoices/{invoice_id}/reject")
def admin_reject_invoice(
    invoice_id: uuid.UUID,
    payload: RejectInvoiceRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
) -> dict:
    """Reject an invalid or unverified payment proof."""
    invoice = db.execute(
        select(SubscriptionInvoice).where(SubscriptionInvoice.id == invoice_id)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "INVOICE_NOT_FOUND", "message": "Invoice tidak ditemukan."},
        )

    invoice.status = "rejected"
    db.add(invoice)

    record_audit_log(
        db,
        tenant_id=invoice.tenant_id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="admin.invoice_reject",
        module="admin",
        entity_type="subscription_invoice",
        entity_id=invoice.id,
        summary=f"Admin menolak pembayaran {invoice.invoice_number}" + (f": {payload.reason}" if payload.reason else ""),
        ip_address=extract_client_ip(request),
    )
    db.commit()
    return {"ok": True, "message": f"Pembayaran {invoice.invoice_number} ditolak."}
