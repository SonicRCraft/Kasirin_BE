from datetime import datetime, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, require_permission
from app.models.pos import Category
from app.schemas.pos import CategoryCreateRequest, CategoryResponse
from app.services.audit_service import extract_client_ip, record_audit_log

router = APIRouter()


@router.get("", response_model=list[CategoryResponse])
def list_categories(
    ctx: CurrentUserContext = Depends(require_permission("product.view")),
    db: Session = Depends(get_db),
) -> list[CategoryResponse]:
    rows = db.execute(
        select(Category)
        .where(Category.tenant_id == ctx.tenant.id, Category.deleted_at.is_(None))
        .order_by(Category.category_name.asc())
    ).scalars().all()
    return [
        CategoryResponse(id=c.id, category_name=c.category_name, created_at=c.created_at)
        for c in rows
    ]


@router.post("", response_model=CategoryResponse, status_code=status.HTTP_201_CREATED)
def create_category(
    payload: CategoryCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("product.manage")),
    db: Session = Depends(get_db),
) -> CategoryResponse:
    cat = Category(tenant_id=ctx.tenant.id, category_name=payload.category_name.strip())
    db.add(cat)
    db.flush()

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="category.create",
        module="product",
        entity_type="category",
        entity_id=cat.id,
        summary=f"Menambahkan kategori '{cat.category_name}'",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(cat)
    return CategoryResponse(id=cat.id, category_name=cat.category_name, created_at=cat.created_at)


@router.put("/{category_id}", response_model=CategoryResponse)
def update_category(
    category_id: uuid.UUID,
    payload: CategoryCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("product.manage")),
    db: Session = Depends(get_db),
) -> CategoryResponse:
    cat = db.execute(
        select(Category).where(
            Category.id == category_id,
            Category.tenant_id == ctx.tenant.id,
            Category.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not cat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "CATEGORY_NOT_FOUND", "message": "Kategori tidak ditemukan."},
        )
    cat.category_name = payload.category_name.strip()
    db.add(cat)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="category.update",
        module="product",
        entity_type="category",
        entity_id=cat.id,
        summary=f"Mengubah kategori menjadi '{cat.category_name}'",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(cat)
    return CategoryResponse(id=cat.id, category_name=cat.category_name, created_at=cat.created_at)


@router.delete("/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_category(
    category_id: uuid.UUID,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("product.manage")),
    db: Session = Depends(get_db),
) -> None:
    cat = db.execute(
        select(Category).where(
            Category.id == category_id,
            Category.tenant_id == ctx.tenant.id,
            Category.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not cat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "CATEGORY_NOT_FOUND", "message": "Kategori tidak ditemukan."},
        )
    cat.deleted_at = datetime.now(timezone.utc)
    db.add(cat)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="category.delete",
        module="product",
        entity_type="category",
        entity_id=cat.id,
        summary=f"Menghapus kategori '{cat.category_name}'",
        ip_address=extract_client_ip(request),
    )

    db.commit()
