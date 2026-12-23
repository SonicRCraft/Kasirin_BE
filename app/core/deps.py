from dataclasses import dataclass
from datetime import datetime, timezone
import uuid

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import decode_access_token
from app.models.auth import Permission, Role, RolePermission, Tenant, User
from app.models.subscription import SubscriptionPlan, TenantAddon, TenantSubscription

bearer_scheme = HTTPBearer(auto_error=False)
TRIAL_MAX_USERS = 3


@dataclass
class CurrentUserContext:
    user: User
    tenant: Tenant
    role: Role
    permissions: set[str]
    plan: SubscriptionPlan
    subscription: TenantSubscription


@dataclass
class SeatQuotaInfo:
    plan: SubscriptionPlan
    subscription: TenantSubscription
    base_max_users: int
    addon_users: int
    effective_max_users: int
    active_users: int
    remaining_slots: int


def get_tenant_subscription_and_plan(
    db: Session, tenant_id: uuid.UUID
) -> tuple[TenantSubscription, SubscriptionPlan]:
    """Fetch the latest active or trialing subscription and its plan for a tenant."""
    stmt = (
        select(TenantSubscription, SubscriptionPlan)
        .join(SubscriptionPlan, TenantSubscription.plan_id == SubscriptionPlan.id)
        .where(
            TenantSubscription.tenant_id == tenant_id,
            TenantSubscription.status.in_(["trialing", "active"]),
        )
        .order_by(TenantSubscription.created_at.desc())
        .limit(1)
    )
    row = db.execute(stmt).first()
    if row:
        return row[0], row[1]

    fallback_stmt = (
        select(TenantSubscription, SubscriptionPlan)
        .join(SubscriptionPlan, TenantSubscription.plan_id == SubscriptionPlan.id)
        .where(TenantSubscription.tenant_id == tenant_id)
        .order_by(TenantSubscription.created_at.desc())
        .limit(1)
    )
    row = db.execute(fallback_stmt).first()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "NO_SUBSCRIPTION", "message": "Toko belum memiliki paket langganan aktif."},
        )
    return row[0], row[1]


def ensure_active_subscription(ctx: CurrentUserContext) -> None:
    """Block access to main app endpoints if tenant trial/paid subscription is not active."""
    if ctx.role.code == "superadmin":
        return
    sub = ctx.subscription
    now = datetime.now(timezone.utc)
    if sub.status == "pending_payment":
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "code": "PAYMENT_REQUIRED",
                "message": "Akun toko Anda belum aktif karena pembayaran paket belum diselesaikan. Silakan selesaikan pembayaran terlebih dahulu.",
            },
        )
    ends_at = sub.ends_at if sub.ends_at.tzinfo else sub.ends_at.replace(tzinfo=timezone.utc)
    if sub.status not in ("trialing", "active") or ends_at <= now:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "code": "SUBSCRIPTION_EXPIRED",
                "message": "Masa uji coba atau langganan toko Anda telah berakhir. Silakan pilih atau perpanjang paket di halaman utama KiosHub.",
            },
        )


def get_tenant_seat_quota(db: Session, tenant_id: uuid.UUID) -> SeatQuotaInfo:
    """Compute effective user seat limit = plan.max_users + SUM(active extra_user addons), capped at TRIAL_MAX_USERS during Free Trial."""
    subscription, plan = get_tenant_subscription_and_plan(db, tenant_id)
    now = datetime.now(timezone.utc)
    is_trial = subscription.status == "trialing"

    addon_sum = db.execute(
        select(func.coalesce(func.sum(TenantAddon.quantity), 0)).where(
            TenantAddon.tenant_id == tenant_id,
            TenantAddon.addon_type == "extra_user",
            TenantAddon.status == "active",
            TenantAddon.expires_at > now,
        )
    ).scalar_one()

    active_users = db.execute(
        select(func.count(User.id)).where(
            User.tenant_id == tenant_id,
            User.is_active.is_(True),
            User.deleted_at.is_(None),
        )
    ).scalar_one()

    base_max = TRIAL_MAX_USERS if is_trial else int(plan.max_users)
    addon_int = 0 if is_trial else int(addon_sum or 0)
    effective_max = base_max + addon_int
    active_int = int(active_users or 0)

    return SeatQuotaInfo(
        plan=plan,
        subscription=subscription,
        base_max_users=base_max,
        addon_users=addon_int,
        effective_max_users=effective_max,
        active_users=active_int,
        remaining_slots=max(0, effective_max - active_int),
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> CurrentUserContext:
    """Authenticate Bearer JWT and resolve tenant, role, permissions, and plan."""
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHORIZED", "message": "Token autentikasi tidak ditemukan."},
        )

    try:
        payload = decode_access_token(credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "TOKEN_EXPIRED", "message": "Sesi login telah berakhir, silakan refresh atau login ulang."},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_TOKEN", "message": "Token tidak valid."},
        )

    if payload.get("type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_TOKEN_TYPE", "message": "Tipe token tidak valid."},
        )

    try:
        user_id = uuid.UUID(str(payload["sub"]))
        tenant_id = uuid.UUID(str(payload["tenant_id"]))
    except (KeyError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_TOKEN_CLAIMS", "message": "Klaim token tidak lengkap."},
        )

    row = db.execute(
        select(User, Tenant, Role)
        .join(Tenant, User.tenant_id == Tenant.id)
        .join(Role, User.role_id == Role.id)
        .where(
            User.id == user_id,
            User.tenant_id == tenant_id,
            User.deleted_at.is_(None),
            Tenant.deleted_at.is_(None),
        )
    ).first()

    if not row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "USER_NOT_FOUND", "message": "Akun pengguna tidak ditemukan."},
        )

    user, tenant, role = row
    if not user.is_active or not tenant.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ACCOUNT_INACTIVE", "message": "Akun atau toko sedang dinonaktifkan."},
        )

    perm_codes = db.execute(
        select(Permission.code)
        .join(RolePermission, Permission.id == RolePermission.permission_id)
        .where(RolePermission.role_id == role.id)
    ).scalars().all()

    subscription, plan = get_tenant_subscription_and_plan(db, tenant.id)

    return CurrentUserContext(
        user=user,
        tenant=tenant,
        role=role,
        permissions=set(perm_codes),
        plan=plan,
        subscription=subscription,
    )


def require_billing_access(
    ctx: CurrentUserContext = Depends(get_current_user),
) -> CurrentUserContext:
    """Allow Owner/billing manager to access subscription renewal even if expired (not pending_payment)."""
    if ctx.role.code == "superadmin":
        return ctx
    if ctx.subscription.status == "pending_payment":
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "code": "PAYMENT_REQUIRED",
                "message": "Pembayaran paket awal belum diselesaikan.",
            },
        )
    if "billing.manage" not in ctx.permissions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FORBIDDEN",
                "message": "Hanya Pemilik Toko (Owner) yang dapat mengelola paket langganan.",
            },
        )
    return ctx


def require_permission(permission_code: str):
    """Dependency factory enforcing active subscription and RBAC permission."""

    def _checker(ctx: CurrentUserContext = Depends(get_current_user)) -> CurrentUserContext:
        if ctx.role.code == "superadmin":
            return ctx
        ensure_active_subscription(ctx)
        if permission_code not in ctx.permissions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "FORBIDDEN",
                    "message": f"Anda tidak memiliki izin '{permission_code}' untuk aksi ini.",
                },
            )
        return ctx

    return _checker


def require_premium(ctx: CurrentUserContext = Depends(get_current_user)) -> CurrentUserContext:
    """Ensure the tenant has an active Premium plan."""
    if ctx.role.code == "superadmin":
        return ctx
    ensure_active_subscription(ctx)
    if ctx.plan.code != "premium":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FEATURE_LOCKED_PREMIUM",
                "message": "Fitur ini hanya tersedia pada Paket Premium.",
            },
        )
    return ctx


def require_owner_or_superadmin(
    ctx: CurrentUserContext = Depends(get_current_user),
) -> CurrentUserContext:
    """Ensure active subscription and only Owner or SuperAdmin can inspect audit logs."""
    ensure_active_subscription(ctx)
    if ctx.role.code not in ("owner", "superadmin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FORBIDDEN_AUDIT_ACCESS",
                "message": "Audit Log hanya dapat dilihat oleh Pemilik Toko (Owner) atau SuperAdmin.",
            },
        )
    return ctx


def require_superadmin(
    ctx: CurrentUserContext = Depends(get_current_user),
) -> CurrentUserContext:
    """Ensure only platform SuperAdmin can access global admin endpoints."""
    if ctx.role.code != "superadmin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FORBIDDEN_SUPERADMIN_ONLY",
                "message": "Akses ditolak. Halaman ini khusus untuk SuperAdmin KiosHub.",
            },
        )
    return ctx
