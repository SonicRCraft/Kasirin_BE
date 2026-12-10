import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, require_owner_or_superadmin
from app.models.audit import AuditLog
from app.schemas.audit import AuditLogListResponse, AuditLogResponse

router = APIRouter()


@router.get("", response_model=AuditLogListResponse)
def list_audit_logs(
    module: str | None = Query(default=None),
    actor_id: uuid.UUID | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: CurrentUserContext = Depends(require_owner_or_superadmin),
    db: Session = Depends(get_db),
) -> AuditLogListResponse:
    """List tenant activity audit logs (exclusively accessible by Owner or SuperAdmin)."""
    base_filters = [AuditLog.tenant_id == ctx.tenant.id]
    if module:
        base_filters.append(AuditLog.module == module.strip())
    if actor_id:
        base_filters.append(AuditLog.actor_id == actor_id)
    if search:
        pattern = f"%{search.strip()}%"
        base_filters.append(
            or_(
                AuditLog.summary.ilike(pattern),
                AuditLog.action.ilike(pattern),
                AuditLog.actor_name.ilike(pattern),
            )
        )

    total = int(
        db.execute(select(func.count(AuditLog.id)).where(*base_filters)).scalar_one() or 0
    )

    rows = db.execute(
        select(AuditLog)
        .where(*base_filters)
        .order_by(AuditLog.created_at.desc())
        .offset(offset)
        .limit(limit)
    ).scalars().all()

    return AuditLogListResponse(
        items=[
            AuditLogResponse(
                id=row.id,
                actor_id=row.actor_id,
                actor_name=row.actor_name,
                actor_role=row.actor_role,
                action=row.action,
                module=row.module,
                entity_type=row.entity_type,
                entity_id=row.entity_id,
                summary=row.summary,
                metadata_json=row.metadata_json or {},
                ip_address=row.ip_address,
                created_at=row.created_at,
            )
            for row in rows
        ],
        total=total,
    )
