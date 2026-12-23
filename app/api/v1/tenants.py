from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, get_current_user, require_permission
from app.core.minio_client import minio_storage
from app.schemas.auth import TenantSummary
from app.schemas.tenant_user import TenantProfileUpdate
from app.services.audit_service import extract_client_ip, record_audit_log
from app.services.auth_service import build_media_proxy_url, validate_custom_subdomain

router = APIRouter()

@router.get("/check-subdomain")
def check_subdomain_availability(
    slug: str = Query(..., min_length=1, max_length=60),
    db: Session = Depends(get_db),
) -> dict:
    """Check whether a custom store subdomain is valid and available."""
    clean, err = validate_custom_subdomain(db, slug)
    if err:
        return {"slug": clean, "available": False, "message": err}
    return {
        "slug": clean,
        "available": True,
        "message": f"Subdomain {clean}.kioshub.my.id tersedia!",
    }


ALLOWED_IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
MAX_IMAGE_BYTES = 2 * 1024 * 1024


def _to_tenant_summary(ctx: CurrentUserContext) -> TenantSummary:
    t = ctx.tenant
    return TenantSummary(
        id=t.id,
        tenant_name=t.tenant_name,
        slug=t.slug,
        business_type=t.business_type,
        phone=t.phone,
        address=t.address,
        logo_object_key=t.logo_object_key,
        logo_url=build_media_proxy_url(t.logo_object_key),
        receipt_footer=t.receipt_footer,
    )


@router.get("/profile", response_model=TenantSummary)
def get_profile(
    ctx: CurrentUserContext = Depends(get_current_user),
) -> TenantSummary:
    return _to_tenant_summary(ctx)


@router.put("/profile", response_model=TenantSummary)
def update_profile(
    payload: TenantProfileUpdate,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("tenant.manage")),
    db: Session = Depends(get_db),
) -> TenantSummary:
    t = ctx.tenant
    t.tenant_name = payload.tenant_name.strip()
    t.business_type = payload.business_type
    t.phone = payload.phone
    t.address = payload.address
    t.receipt_footer = payload.receipt_footer
    db.add(t)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="tenant.update",
        module="tenant",
        entity_type="tenant",
        entity_id=t.id,
        summary=f"Memperbarui profil & kop struk toko '{t.tenant_name}'",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(t)
    return _to_tenant_summary(ctx)


@router.post("/logo", response_model=TenantSummary)
async def upload_logo(
    request: Request,
    file: UploadFile = File(...),
    ctx: CurrentUserContext = Depends(require_permission("tenant.manage")),
    db: Session = Depends(get_db),
) -> TenantSummary:
    if file.content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_FILE_TYPE", "message": "Format logo harus JPG, PNG, atau WebP."},
        )
    data = await file.read()
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "FILE_TOO_LARGE", "message": "Ukuran logo maksimal 2 MB."},
        )

    ext = ALLOWED_IMAGE_TYPES.get(file.content_type) or Path(file.filename or "logo.png").suffix or ".png"
    object_key = f"{ctx.tenant.id}/branding/logo{ext}"
    minio_storage.upload_bytes(object_key, data, content_type=file.content_type or "image/png")

    if ctx.tenant.logo_object_key and ctx.tenant.logo_object_key != object_key:
        minio_storage.delete_object(ctx.tenant.logo_object_key)

    ctx.tenant.logo_object_key = object_key
    db.add(ctx.tenant)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="tenant.logo_upload",
        module="tenant",
        entity_type="tenant",
        entity_id=ctx.tenant.id,
        summary="Mengunggah logo toko baru ke MinIO",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(ctx.tenant)
    return _to_tenant_summary(ctx)
