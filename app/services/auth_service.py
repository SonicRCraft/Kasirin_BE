from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
import secrets
import uuid

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import get_tenant_subscription_and_plan
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.models.auth import Permission, RefreshToken, Role, RolePermission, Tenant, User
from app.models.pos import Category
from app.models.subscription import SubscriptionInvoice, SubscriptionPlan, TenantAddon, TenantSubscription
from app.schemas.auth import (
    AuthResponse,
    LoginRequest,
    MeResponse,
    PlanSummary,
    RegisterRequest,
    TenantSummary,
    TokenPairResponse,
    UserSummary,
)
from app.services.audit_service import record_audit_log
from app.services.seed import ROLE_PERMISSION_MAP, seed_core_data

USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9._-]{3,50}$")
SUBDOMAIN_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]{1,30}[a-z0-9])?$")
RESERVED_SUBDOMAINS = {
    "www", "app", "api", "admin", "superadmin", "root", "staging", "dev", "test", "demo",
    "sandbox", "mail", "smtp", "imap", "pop", "ftp", "cdn", "s3", "minio", "assets",
    "static", "media", "status", "docs", "help", "support", "billing", "pay", "invoice",
    "auth", "login", "register", "oauth", "sso", "kioshub", "blog", "shop",
}


def validate_custom_subdomain(
    db: Session,
    raw_slug: str,
    exclude_tenant_id: uuid.UUID | None = None,
) -> tuple[str, str | None]:
    clean = raw_slug.strip().lower()
    if len(clean) < 3 or len(clean) > 32:
        return clean, "Subdomain harus terdiri dari 3–32 karakter."
    if "--" in clean or not SUBDOMAIN_PATTERN.match(clean):
        return clean, "Subdomain hanya boleh berisi huruf kecil, angka, dan tanda hubung (-) tanpa spasi atau simbol khusus."
    if clean in RESERVED_SUBDOMAINS:
        return clean, f"Subdomain '{clean}' dicadangkan oleh sistem dan tidak dapat digunakan."
    stmt = select(Tenant.id).where(Tenant.slug == clean)
    if exclude_tenant_id is not None:
        stmt = stmt.where(Tenant.id != exclude_tenant_id)
    exists = db.execute(stmt).first()
    if exists:
        return clean, f"Subdomain '{clean}.kioshub.my.id' sudah digunakan oleh toko lain."
    return clean, None


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return cleaned[:70] or "toko"


def _unique_slug(db: Session, base_name: str) -> str:
    base = _slugify(base_name)
    candidate = base
    for _ in range(10):
        exists = db.execute(select(Tenant.id).where(Tenant.slug == candidate)).first()
        if not exists:
            return candidate
        candidate = f"{base}-{secrets.token_hex(2)}"
    return f"{base}-{uuid.uuid4().hex[:6]}"


def build_media_proxy_url(object_key: str | None) -> str | None:
    if not object_key:
        return None
    return f"{settings.API_V1_PREFIX}/media/object?key={object_key}"


def build_me_response(
    db: Session,
    user: User,
    tenant: Tenant,
    role: Role,
    permissions: set[str],
    subscription: TenantSubscription,
    plan: SubscriptionPlan,
) -> MeResponse:
    pending_invoice_id: uuid.UUID | None = None
    pending_invoice_number: str | None = None
    pending_amount: float | None = None

    if subscription.status == "pending_payment":
        inv = db.execute(
            select(SubscriptionInvoice)
            .where(
                SubscriptionInvoice.tenant_id == tenant.id,
                SubscriptionInvoice.subscription_id == subscription.id,
                SubscriptionInvoice.status == "unpaid",
            )
            .order_by(SubscriptionInvoice.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if inv:
            pending_invoice_id = inv.id
            pending_invoice_number = inv.invoice_number
            pending_amount = float(inv.amount)

    return MeResponse(
        user=UserSummary(
            id=user.id,
            username=user.username,
            email=user.email,
            full_name=user.full_name,
            phone=user.phone,
            address=user.address,
            is_active=user.is_active,
            role_code=role.code,
            role_name=role.role_name,
            last_login_at=user.last_login_at,
        ),
        tenant=TenantSummary(
            id=tenant.id,
            tenant_name=tenant.tenant_name,
            slug=tenant.slug,
            business_type=tenant.business_type,
            phone=tenant.phone,
            address=tenant.address,
            logo_object_key=tenant.logo_object_key,
            logo_url=build_media_proxy_url(tenant.logo_object_key),
            receipt_footer=tenant.receipt_footer,
        ),
        permissions=sorted(permissions),
        plan=PlanSummary(
            id=plan.id,
            code=plan.code,
            name=plan.name,
            monthly_price=float(plan.monthly_price),
            max_users=plan.max_users,
            features=plan.features or {},
        ),
        subscription_status=subscription.status,
        subscription_ends_at=subscription.ends_at,
        pending_invoice_id=pending_invoice_id,
        pending_invoice_number=pending_invoice_number,
        pending_amount=pending_amount,
    )


def _issue_token_pair(
    db: Session,
    user: User,
    role_code: str,
    device_info: str | None = None,
) -> TokenPairResponse:
    access_token = create_access_token(
        subject=str(user.id),
        tenant_id=str(user.tenant_id),
        role_code=role_code,
    )
    raw_refresh = generate_refresh_token()
    expires_at = datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    db.add(
        RefreshToken(
            user_id=user.id,
            tenant_id=user.tenant_id,
            token_hash=hash_refresh_token(raw_refresh),
            device_info=device_info,
            expires_at=expires_at,
        )
    )
    return TokenPairResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


def register_tenant(
    db: Session,
    payload: RegisterRequest,
    device_info: str | None = None,
    ip_address: str | None = None,
) -> AuthResponse:
    """Register a new UMKM tenant, seed roles/permissions, owner account, and subscription."""
    seed_core_data(db)

    plan = db.execute(
        select(SubscriptionPlan).where(
            SubscriptionPlan.code == payload.plan_code,
            SubscriptionPlan.is_active.is_(True),
        )
    ).scalar_one_or_none()
    if not plan:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "PLAN_NOT_FOUND", "message": "Paket langganan tidak ditemukan. Silakan pilih paket di halaman harga KiosHub."},
        )

    if payload.registration_mode == "trial" and payload.extra_users > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "TRIAL_NO_ADDON",
                "message": "Tambahan slot user (Add User) tidak tersedia pada Free Trial. Pilih Paket Reguler atau Premium untuk menambahkan slot user.",
            },
        )

    if payload.plan_code == "premium" and payload.registration_mode == "trial":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "TRIAL_ONLY_FOR_REGULAR",
                "message": "Uji coba gratis 14 hari hanya tersedia untuk Paket Reguler (Biasa). Untuk Paket Premium, silakan pilih pembelian paket langsung.",
            },
        )

    clean_username = payload.username.strip().lower()
    clean_email = payload.email.strip().lower()

    if not USERNAME_PATTERN.match(clean_username):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "INVALID_USERNAME",
                "message": "Username hanya boleh berisi huruf, angka, titik (.), garis bawah (_), atau tanda hubung (-) sepanjang 3–50 karakter tanpa spasi.",
            },
        )

    existing_email = db.execute(
        select(User.id).where(
            User.email == clean_email,
            User.deleted_at.is_(None),
        )
    ).first()
    if existing_email:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "EMAIL_ALREADY_REGISTERED",
                "message": f"Email '{clean_email}' sudah terdaftar pada toko lain. Gunakan email lain atau langsung masuk ke WebKasir.",
            },
        )

    existing_username = db.execute(
        select(User.id).where(
            User.username == clean_username,
            User.deleted_at.is_(None),
        )
    ).first()
    if existing_username:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "USERNAME_ALREADY_REGISTERED",
                "message": f"Username '{clean_username}' sudah digunakan oleh pengguna lain. Silakan pilih username yang berbeda.",
            },
        )

    if payload.subdomain and payload.subdomain.strip():
        slug, sub_err = validate_custom_subdomain(db, payload.subdomain)
        if sub_err:
            code = "SUBDOMAIN_TAKEN" if "sudah digunakan" in sub_err else "INVALID_SUBDOMAIN"
            st = status.HTTP_409_CONFLICT if code == "SUBDOMAIN_TAKEN" else status.HTTP_422_UNPROCESSABLE_ENTITY
            raise HTTPException(status_code=st, detail={"code": code, "message": sub_err})
    else:
        slug = _unique_slug(db, payload.tenant_name)
    tenant = Tenant(
        tenant_name=payload.tenant_name.strip(),
        slug=slug,
        business_type=payload.business_type,
        phone=payload.phone,
        address=payload.address,
        receipt_footer="Terima kasih sudah berbelanja!",
        is_active=True,
    )
    db.add(tenant)
    db.flush()

    all_perms = {
        p.code: p for p in db.execute(select(Permission)).scalars().all()
    }
    role_definitions = [
        ("owner", "Pemilik Toko", "Akses penuh pemilik toko", True),
        ("kasir", "Kasir", "Akses kasir POS dan cetak struk", True),
        ("admin_gudang", "Admin Gudang", "Akses stok, supplier & EOQ/ROP (Premium)", True),
    ]
    roles_by_code: dict[str, Role] = {}
    for code, name, desc, is_sys in role_definitions:
        role = Role(
            tenant_id=tenant.id,
            code=code,
            role_name=name,
            description=desc,
            is_system=is_sys,
        )
        db.add(role)
        db.flush()
        roles_by_code[code] = role
        for perm_code in ROLE_PERMISSION_MAP[code]:
            perm = all_perms.get(perm_code)
            if perm:
                db.add(RolePermission(role_id=role.id, permission_id=perm.id))

    now = datetime.now(timezone.utc)
    owner_role = roles_by_code["owner"]
    user = User(
        tenant_id=tenant.id,
        role_id=owner_role.id,
        username=clean_username,
        email=clean_email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        phone=payload.phone,
        is_active=True,
        last_login_at=now,
    )
    db.add(user)
    db.flush()

    if payload.registration_mode == "paid":
        subscription = TenantSubscription(
            tenant_id=tenant.id,
            plan_id=plan.id,
            status="pending_payment",
            starts_at=now,
            ends_at=now,
            auto_renew=True,
        )
        db.add(subscription)
        db.flush()
        addon_unit = Decimal("15000.00")
        total_amount = plan.monthly_price + (addon_unit * payload.extra_users)
        db.add(
            SubscriptionInvoice(
                tenant_id=tenant.id,
                subscription_id=subscription.id,
                invoice_number=f"SUB-{now:%Y%m%d}-{secrets.token_hex(3).upper()}",
                invoice_type="initial_plan",
                amount=total_amount,
                status="unpaid",
            )
        )
        if payload.extra_users > 0:
            db.add(
                TenantAddon(
                    tenant_id=tenant.id,
                    addon_type="extra_user",
                    quantity=payload.extra_users,
                    unit_price=addon_unit,
                    status="pending",
                    starts_at=now,
                    expires_at=now,
                )
            )
        summary_mode = f"menunggu pembayaran (+{payload.extra_users} user)" if payload.extra_users else "menunggu pembayaran"
    else:
        subscription = TenantSubscription(
            tenant_id=tenant.id,
            plan_id=plan.id,
            status="trialing",
            starts_at=now,
            ends_at=now + timedelta(days=14),
            auto_renew=True,
        )
        db.add(subscription)
        summary_mode = "trial 14 hari"

    for cat_name in ["Sembako", "Minuman", "Makanan Ringan", "Kebutuhan Rumah"]:
        db.add(Category(tenant_id=tenant.id, category_name=cat_name))

    tokens = _issue_token_pair(db, user, owner_role.code, device_info=device_info)
    record_audit_log(
        db,
        tenant_id=tenant.id,
        actor_id=user.id,
        actor_name=user.full_name,
        actor_role=owner_role.code,
        action="auth.register",
        module="auth",
        entity_type="tenant",
        entity_id=tenant.id,
        summary=f"Mendaftarkan toko baru '{tenant.tenant_name}' ({plan.name} - {summary_mode})",
        ip_address=ip_address,
    )

    db.commit()
    db.refresh(user)
    db.refresh(tenant)
    db.refresh(subscription)

    owner_perms = set(ROLE_PERMISSION_MAP["owner"])
    me = build_me_response(db, user, tenant, owner_role, owner_perms, subscription, plan)
    return AuthResponse(tokens=tokens, me=me)


def login_user(
    db: Session,
    payload: LoginRequest,
    device_info: str | None = None,
    require_superadmin_only: bool = False,
) -> AuthResponse:
    """Authenticate user (intentionally NOT recorded in audit_logs)."""
    ident = payload.identifier.strip().lower()
    stmt = (
        select(User, Tenant, Role)
        .join(Tenant, User.tenant_id == Tenant.id)
        .join(Role, User.role_id == Role.id)
        .where(
            or_(User.email == ident, User.username == ident),
            User.deleted_at.is_(None),
            Tenant.deleted_at.is_(None),
        )
    )
    if payload.tenant_slug:
        stmt = stmt.where(Tenant.slug == payload.tenant_slug.strip().lower())

    rows = db.execute(stmt).all()
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_CREDENTIALS", "message": "Email/username atau password salah."},
        )

    matched = None
    for user, tenant, role in rows:
        if verify_password(payload.password, user.password_hash):
            matched = (user, tenant, role)
            break

    if not matched:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_CREDENTIALS", "message": "Email/username atau password salah."},
        )

    user, tenant, role = matched
    if require_superadmin_only and role.code != "superadmin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "SUPERADMIN_HOST_ONLY",
                "message": f"Domain app.kioshub.my.id hanya dapat diakses oleh SuperAdmin. Silakan masuk melalui alamat toko Anda ({tenant.slug}.kioshub.my.id).",
            },
        )
    if not user.is_active or not tenant.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "ACCOUNT_INACTIVE", "message": "Akun atau toko Anda tidak aktif."},
        )

    subscription, plan = get_tenant_subscription_and_plan(db, tenant.id)
    now = datetime.now(timezone.utc)
    if subscription.status == "pending_payment":
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "code": "PAYMENT_REQUIRED",
                "message": "Toko Anda belum menyelesaikan pembayaran paket. Selesaikan pembayaran terlebih dahulu di halaman pendaftaran KiosHub sebelum masuk ke aplikasi.",
            },
        )
    ends_at = (
        subscription.ends_at
        if subscription.ends_at.tzinfo
        else subscription.ends_at.replace(tzinfo=timezone.utc)
    )
    if (subscription.status not in ("trialing", "active") or ends_at <= now) and role.code != "owner":
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={
                "code": "SUBSCRIPTION_EXPIRED",
                "message": "Masa aktif paket toko telah berakhir. Hubungi Pemilik Toko untuk memperpanjang paket.",
            },
        )

    user.last_login_at = now
    tokens = _issue_token_pair(db, user, role.code, device_info=device_info)
    db.commit()

    perm_codes = set(
        db.execute(
            select(Permission.code)
            .join(RolePermission, Permission.id == RolePermission.permission_id)
            .where(RolePermission.role_id == role.id)
        ).scalars().all()
    )
    me = build_me_response(db, user, tenant, role, perm_codes, subscription, plan)
    return AuthResponse(tokens=tokens, me=me)


def refresh_access_token(
    db: Session,
    raw_refresh_token: str,
    device_info: str | None = None,
) -> TokenPairResponse:
    """Rotate refresh token (intentionally NOT recorded in audit_logs)."""
    token_hash = hash_refresh_token(raw_refresh_token)
    now = datetime.now(timezone.utc)
    rt = db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    ).scalar_one_or_none()

    if not rt or rt.revoked_at is not None or rt.expires_at <= now:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "INVALID_REFRESH_TOKEN", "message": "Refresh token tidak valid atau sudah kedaluwarsa."},
        )

    row = db.execute(
        select(User, Role)
        .join(Role, User.role_id == Role.id)
        .where(
            User.id == rt.user_id,
            User.deleted_at.is_(None),
            User.is_active.is_(True),
        )
    ).first()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "USER_INACTIVE", "message": "Akun pengguna tidak aktif."},
        )

    user, role = row
    rt.revoked_at = now
    new_pair = _issue_token_pair(db, user, role.code, device_info=device_info)
    db.commit()
    return new_pair


def logout_user(db: Session, raw_refresh_token: str | None, ip_address: str | None = None) -> None:
    """Revoke refresh token on logout and record audit log."""
    if not raw_refresh_token:
        return
    token_hash = hash_refresh_token(raw_refresh_token)
    rt = db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    ).scalar_one_or_none()
    if rt and rt.revoked_at is None:
        rt.revoked_at = datetime.now(timezone.utc)
        row = db.execute(
            select(User, Role)
            .join(Role, User.role_id == Role.id)
            .where(User.id == rt.user_id)
        ).first()
        if row:
            u, r = row
            record_audit_log(
                db,
                tenant_id=rt.tenant_id,
                actor_id=u.id,
                actor_name=u.full_name,
                actor_role=r.code,
                action="auth.logout",
                module="auth",
                summary=f"{u.full_name} keluar dari sesi KiosHub",
                ip_address=ip_address,
            )
        db.commit()
