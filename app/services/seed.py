from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_password
from app.models.auth import Permission, Role, RolePermission, Tenant, User
from app.models.subscription import SubscriptionPlan, TenantSubscription

PERMISSIONS_CATALOG = [
    ("dashboard.view", "dashboard", "Melihat dashboard ringkasan penjualan"),
    ("pos.view", "pos", "Melihat riwayat transaksi & struk"),
    ("pos.create", "pos", "Membuat transaksi penjualan di kasir"),
    ("pos.void", "pos", "Membatalkan (void) transaksi penjualan"),
    ("product.view", "product", "Melihat daftar produk & kategori"),
    ("product.manage", "product", "Mengelola produk, kategori & stok dasar"),
    ("user.manage", "user", "Mengelola akun kasir/staff & role"),
    ("billing.manage", "billing", "Mengelola paket langganan & add-on user"),
    ("tenant.manage", "tenant", "Mengelola profil toko, logo & pengaturan struk"),
    ("inventory.manage", "inventory", "Mengelola stok lanjutan, supplier, EOQ & ROP"),
    ("audit.view", "audit", "Melihat catatan aktivitas (Audit Log) toko"),
]

ROLE_PERMISSION_MAP: dict[str, list[str]] = {
    "owner": [code for code, _, _ in PERMISSIONS_CATALOG],
    "kasir": [
        "dashboard.view",
        "pos.view",
        "pos.create",
        "product.view",
    ],
    "admin_gudang": [
        "dashboard.view",
        "product.view",
        "product.manage",
        "inventory.manage",
    ],
}

SUBSCRIPTION_PLANS_SEED = [
    {
        "code": "biasa",
        "name": "Paket Biasa",
        "monthly_price": Decimal("49000.00"),
        "max_users": 5,
        "features": {
            "pos": True,
            "receipt_thermal": True,
            "receipt_pdf_minio": True,
            "whatsapp_share": True,
            "basic_dashboard": True,
            "basic_stock": True,
            "custom_logo": False,
            "eoq_rop": False,
            "stock_movements": False,
            "purchase_orders": False,
            "gross_profit_analytics": False,
        },
    },
    {
        "code": "premium",
        "name": "Paket Premium",
        "monthly_price": Decimal("149000.00"),
        "max_users": 15,
        "features": {
            "pos": True,
            "receipt_thermal": True,
            "receipt_pdf_minio": True,
            "whatsapp_share": True,
            "basic_dashboard": True,
            "basic_stock": True,
            "custom_logo": True,
            "eoq_rop": True,
            "stock_movements": True,
            "purchase_orders": True,
            "gross_profit_analytics": True,
        },
    },
]


def seed_core_data(db: Session) -> dict[str, int]:
    """Idempotently seed global permissions, subscription plans, and sync owner role permissions."""
    existing_perms = {
        p.code: p for p in db.execute(select(Permission)).scalars().all()
    }
    perms_created = 0
    for code, module, desc in PERMISSIONS_CATALOG:
        if code not in existing_perms:
            perm = Permission(code=code, module=module, description=desc)
            db.add(perm)
            db.flush()
            existing_perms[code] = perm
            perms_created += 1

    existing_plans = {
        p.code: p for p in db.execute(select(SubscriptionPlan)).scalars().all()
    }
    plans_created = 0
    for plan_data in SUBSCRIPTION_PLANS_SEED:
        if plan_data["code"] not in existing_plans:
            db.add(SubscriptionPlan(**plan_data, is_active=True))
            plans_created += 1

    # Sync any newly added permissions (e.g. audit.view) to existing owner/superadmin roles
    owner_roles = db.execute(
        select(Role).where(Role.code.in_(["owner", "superadmin"]))
    ).scalars().all()
    synced = 0
    for role in owner_roles:
        existing_rp = set(
            db.execute(
                select(RolePermission.permission_id).where(RolePermission.role_id == role.id)
            ).scalars().all()
        )
        for perm in existing_perms.values():
            if perm.id not in existing_rp:
                db.add(RolePermission(role_id=role.id, permission_id=perm.id))
                synced += 1


    # Ensure platform SuperAdmin tenant, role, active subscription, and account exist
    hq_tenant = db.execute(select(Tenant).where(Tenant.slug == "kioshub-admin")).scalar_one_or_none()
    if not hq_tenant:
        hq_tenant = Tenant(
            tenant_name="KiosHub HQ",
            slug="kioshub-admin",
            business_type="lainnya",
            is_active=True,
        )
        db.add(hq_tenant)
        db.flush()

    sa_role = db.execute(
        select(Role).where(Role.tenant_id == hq_tenant.id, Role.code == "superadmin")
    ).scalar_one_or_none()
    if not sa_role:
        sa_role = Role(
            tenant_id=hq_tenant.id,
            code="superadmin",
            role_name="SuperAdmin KiosHub",
            description="Pengelola platform SaaS KiosHub",
            is_system=True,
        )
        db.add(sa_role)
        db.flush()
        for perm in existing_perms.values():
            db.add(RolePermission(role_id=sa_role.id, permission_id=perm.id))

    hq_roles_spec = [
        ("owner", "Pemilik Toko", "Akses penuh pemilik toko", True),
        ("kasir", "Kasir", "Akses kasir POS dan cetak struk", True),
        ("admin_gudang", "Admin Gudang", "Akses stok, supplier & EOQ/ROP (Premium)", True),
    ]
    for r_code, r_name, r_desc, r_sys in hq_roles_spec:
        hq_role = db.execute(
            select(Role).where(Role.tenant_id == hq_tenant.id, Role.code == r_code)
        ).scalar_one_or_none()
        if not hq_role:
            hq_role = Role(
                tenant_id=hq_tenant.id,
                code=r_code,
                role_name=r_name,
                description=r_desc,
                is_system=r_sys,
            )
            db.add(hq_role)
            db.flush()
            for perm_code in ROLE_PERMISSION_MAP[r_code]:
                perm = existing_perms.get(perm_code)
                if perm:
                    db.add(RolePermission(role_id=hq_role.id, permission_id=perm.id))

    prem_plan = db.execute(select(SubscriptionPlan).where(SubscriptionPlan.code == "premium")).scalar_one_or_none()
    if prem_plan:
        hq_sub = db.execute(
            select(TenantSubscription).where(TenantSubscription.tenant_id == hq_tenant.id)
        ).scalar_one_or_none()
        if not hq_sub:
            now = datetime.now(timezone.utc)
            db.add(
                TenantSubscription(
                    tenant_id=hq_tenant.id,
                    plan_id=prem_plan.id,
                    status="active",
                    starts_at=now,
                    ends_at=now + timedelta(days=3650),
                    auto_renew=True,
                )
            )

    sa_user = db.execute(
        select(User).where(
            User.tenant_id == hq_tenant.id,
            User.username == settings.SUPERADMIN_USERNAME,
            User.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not sa_user and settings.SUPERADMIN_PASSWORD:
        db.add(
            User(
                tenant_id=hq_tenant.id,
                role_id=sa_role.id,
                username=settings.SUPERADMIN_USERNAME,
                email=settings.SUPERADMIN_EMAIL,
                full_name="Admin KiosHub",
                password_hash=hash_password(settings.SUPERADMIN_PASSWORD),
                is_active=True,
            )
        )

    db.commit()
    return {
        "permissions_created": perms_created,
        "plans_created": plans_created,
        "role_permissions_synced": synced,
    }
