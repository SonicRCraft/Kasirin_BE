from datetime import datetime
from typing import Any
import uuid

from pydantic import BaseModel


class AuditLogResponse(BaseModel):
    id: uuid.UUID
    actor_id: uuid.UUID | None
    actor_name: str
    actor_role: str
    action: str
    module: str
    entity_type: str | None
    entity_id: str | None
    summary: str
    metadata_json: dict[str, Any]
    ip_address: str | None
    created_at: datetime


class AuditLogListResponse(BaseModel):
    items: list[AuditLogResponse]
    total: int
