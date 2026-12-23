from typing import Any
import uuid

from fastapi import Request
from sqlalchemy.orm import Session

from app.models.audit import AuditLog


def extract_client_ip(request: Request | None) -> str | None:
    if request is None:
        return None
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        return cf_ip.strip()[:64]
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    if request.client:
        return str(request.client.host)[:64]
    return None


def record_audit_log(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    actor_name: str,
    actor_role: str,
    action: str,
    module: str,
    summary: str,
    entity_type: str | None = None,
    entity_id: str | uuid.UUID | None = None,
    metadata: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> AuditLog:
    """Persist an activity audit log entry (never used for login/refresh)."""
    log = AuditLog(
        tenant_id=tenant_id,
        actor_id=actor_id,
        actor_name=actor_name,
        actor_role=actor_role,
        action=action,
        module=module,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        summary=summary,
        metadata_json=metadata or {},
        ip_address=ip_address,
    )
    db.add(log)
    return log
