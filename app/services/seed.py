from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.auth import Permission, Role, RolePermission
from app.models.subscription import SubscriptionPlan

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

    db.commit()
    return {
        "permissions_created": perms_created,
        "plans_created": plans_created,
        "role_permissions_synced": synced,
    }
