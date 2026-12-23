from fastapi import APIRouter, Depends

from app.api.v1 import (
    admin,
    audit_logs,
    auth,
    categories,
    dashboard,
    inventory,
    kasbon,
    media,
    pos,
    products,
    shifts,
    subscriptions,
    tenants,
    users,
)
from app.core.deps import require_permission

api_router = APIRouter()
api_router.include_router(auth.router, prefix="/auth", tags=["Auth"])
api_router.include_router(tenants.router, prefix="/tenant", tags=["Tenant"])
api_router.include_router(users.router, prefix="/users", tags=["Users"])
api_router.include_router(
    users.roles_router,
    prefix="/roles",
    tags=["Roles"],
    dependencies=[Depends(require_permission("user.manage"))],
)
api_router.include_router(subscriptions.router, prefix="/subscriptions", tags=["Subscriptions"])
api_router.include_router(categories.router, prefix="/categories", tags=["Categories"])
api_router.include_router(products.router, prefix="/products", tags=["Products"])
api_router.include_router(pos.router, prefix="/pos", tags=["POS"])
api_router.include_router(shifts.router, prefix="/shifts", tags=["Shifts"])
api_router.include_router(kasbon.router, prefix="/kasbon", tags=["Kasbon"])
api_router.include_router(dashboard.router, prefix="/dashboard", tags=["Dashboard"])
api_router.include_router(inventory.router, prefix="/inventory", tags=["Inventory (Premium)"])
api_router.include_router(audit_logs.router, prefix="/audit-logs", tags=["Audit Logs"])
api_router.include_router(media.router, prefix="/media", tags=["Media"])
api_router.include_router(admin.router, prefix="/admin", tags=["SuperAdmin"])
