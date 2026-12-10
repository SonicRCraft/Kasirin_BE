from datetime import datetime, timezone
from pathlib import Path
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, require_permission
from app.core.minio_client import minio_storage
from app.models.pos import Category, Product
from app.schemas.pos import (
    ProductCreateRequest,
    ProductResponse,
    ProductStockAdjustRequest,
    ProductUpdateRequest,
)
from app.services.audit_service import extract_client_ip, record_audit_log
from app.services.auth_service import build_media_proxy_url
from app.services.inventory_service import (
    ensure_inventory_config,
    record_stock_movement,
    sync_product_stock_alert,
)

router = APIRouter()

ALLOWED_IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
MAX_IMAGE_BYTES = 2 * 1024 * 1024


def _to_product_response(p: Product, cat_name: str | None) -> ProductResponse:
    return ProductResponse(
        id=p.id,
        category_id=p.category_id,
        category_name=cat_name,
        sku=p.sku,
        barcode=p.barcode,
        product_name=p.product_name,
        product_size=p.product_size,
        unit=p.unit,
        cost_price=float(p.cost_price),
        selling_price=float(p.selling_price),
        current_stock=p.current_stock,
        img_object_key=p.img_object_key,
        img_url=build_media_proxy_url(p.img_object_key),
        is_active=p.is_active,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


def _validate_unique_sku_barcode(
    db: Session,
    tenant_id: uuid.UUID,
    sku: str | None,
    barcode: str | None,
    exclude_id: uuid.UUID | None = None,
) -> None:
    if sku:
        stmt = select(Product.id).where(
            Product.tenant_id == tenant_id,
            Product.sku == sku,
            Product.deleted_at.is_(None),
        )
        if exclude_id:
            stmt = stmt.where(Product.id != exclude_id)
        if db.execute(stmt).first():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "DUPLICATE_SKU", "message": f"SKU '{sku}' sudah digunakan produk lain."},
            )
    if barcode:
        stmt = select(Product.id).where(
            Product.tenant_id == tenant_id,
            Product.barcode == barcode,
            Product.deleted_at.is_(None),
        )
        if exclude_id:
            stmt = stmt.where(Product.id != exclude_id)
        if db.execute(stmt).first():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "DUPLICATE_BARCODE", "message": f"Barcode '{barcode}' sudah digunakan produk lain."},
            )


@router.get("", response_model=list[ProductResponse])
def list_products(
    search: str | None = Query(default=None),
    category_id: uuid.UUID | None = Query(default=None),
    barcode: str | None = Query(default=None),
    active_only: bool = Query(default=False),
    ctx: CurrentUserContext = Depends(require_permission("product.view")),
    db: Session = Depends(get_db),
) -> list[ProductResponse]:
    stmt = (
        select(Product, Category.category_name)
        .outerjoin(
            Category,
            (Product.category_id == Category.id) & (Category.deleted_at.is_(None)),
        )
        .where(Product.tenant_id == ctx.tenant.id, Product.deleted_at.is_(None))
    )
    if active_only:
        stmt = stmt.where(Product.is_active.is_(True))
    if category_id:
        stmt = stmt.where(Product.category_id == category_id)
    if barcode:
        stmt = stmt.where(Product.barcode == barcode.strip())
    if search:
        pattern = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                Product.product_name.ilike(pattern),
                Product.sku.ilike(pattern),
                Product.barcode.ilike(pattern),
            )
        )

    rows = db.execute(stmt.order_by(Product.product_name.asc())).all()
    return [_to_product_response(p, cat_name) for p, cat_name in rows]


@router.post("", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def create_product(
    payload: ProductCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("product.manage")),
    db: Session = Depends(get_db),
) -> ProductResponse:
    sku = payload.sku.strip() if payload.sku else None
    barcode = payload.barcode.strip() if payload.barcode else None
    _validate_unique_sku_barcode(db, ctx.tenant.id, sku, barcode)

    cat_name = None
    if payload.category_id:
        cat = db.execute(
            select(Category).where(
                Category.id == payload.category_id,
                Category.tenant_id == ctx.tenant.id,
                Category.deleted_at.is_(None),
            )
        ).scalar_one_or_none()
        if not cat:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "CATEGORY_NOT_FOUND", "message": "Kategori tidak ditemukan."},
            )
        cat_name = cat.category_name

    prod = Product(
        tenant_id=ctx.tenant.id,
        category_id=payload.category_id,
        sku=sku,
        barcode=barcode,
        product_name=payload.product_name.strip(),
        product_size=payload.product_size.strip() if payload.product_size else None,
        unit=payload.unit.strip(),
        cost_price=payload.cost_price,
        selling_price=payload.selling_price,
        current_stock=payload.current_stock,
        is_active=payload.is_active,
    )
    db.add(prod)
    db.flush()

    if prod.current_stock > 0:
        record_stock_movement(
            db,
            tenant_id=ctx.tenant.id,
            product_id=prod.id,
            created_by=ctx.user.id,
            movement_type="initial_stock",
            qty_delta=prod.current_stock,
            stock_before=0,
            stock_after=prod.current_stock,
            reference_type="product_create",
            reference_id=prod.id,
            notes="Stok awal produk baru",
        )

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="product.create",
        module="product",
        entity_type="product",
        entity_id=prod.id,
        summary=f"Menambahkan produk '{prod.product_name}' (stok awal {prod.current_stock} {prod.unit})",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(prod)
    return _to_product_response(prod, cat_name)


@router.put("/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: uuid.UUID,
    payload: ProductUpdateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("product.manage")),
    db: Session = Depends(get_db),
) -> ProductResponse:
    prod = db.execute(
        select(Product).where(
            Product.id == product_id,
            Product.tenant_id == ctx.tenant.id,
            Product.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not prod:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRODUCT_NOT_FOUND", "message": "Produk tidak ditemukan."},
        )

    sku = payload.sku.strip() if payload.sku else None
    barcode = payload.barcode.strip() if payload.barcode else None
    _validate_unique_sku_barcode(db, ctx.tenant.id, sku, barcode, exclude_id=prod.id)

    cat_name = None
    if payload.category_id:
        cat = db.execute(
            select(Category).where(
                Category.id == payload.category_id,
                Category.tenant_id == ctx.tenant.id,
                Category.deleted_at.is_(None),
            )
        ).scalar_one_or_none()
        if not cat:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "CATEGORY_NOT_FOUND", "message": "Kategori tidak ditemukan."},
            )
        cat_name = cat.category_name

    old_stock = prod.current_stock
    prod.category_id = payload.category_id
    prod.sku = sku
    prod.barcode = barcode
    prod.product_name = payload.product_name.strip()
    prod.product_size = payload.product_size.strip() if payload.product_size else None
    prod.unit = payload.unit.strip()
    prod.cost_price = payload.cost_price
    prod.selling_price = payload.selling_price
    prod.current_stock = payload.current_stock
    prod.is_active = payload.is_active
    db.add(prod)

    if old_stock != prod.current_stock:
        record_stock_movement(
            db,
            tenant_id=ctx.tenant.id,
            product_id=prod.id,
            created_by=ctx.user.id,
            movement_type="opname_adjustment",
            qty_delta=prod.current_stock - old_stock,
            stock_before=old_stock,
            stock_after=prod.current_stock,
            reference_type="product_edit",
            reference_id=prod.id,
            notes="Perubahan stok lewat edit produk",
        )
        if ctx.plan.code == "premium":
            cfg = ensure_inventory_config(db, ctx.tenant.id, prod.id)
            sync_product_stock_alert(db, ctx.tenant.id, prod, cfg)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="product.update",
        module="product",
        entity_type="product",
        entity_id=prod.id,
        summary=f"Memperbarui produk '{prod.product_name}' (harga jual Rp {int(prod.selling_price):,})",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(prod)
    return _to_product_response(prod, cat_name)


@router.patch("/{product_id}/stock", response_model=ProductResponse)
def adjust_product_stock(
    product_id: uuid.UUID,
    payload: ProductStockAdjustRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("product.manage")),
    db: Session = Depends(get_db),
) -> ProductResponse:
    prod = db.execute(
        select(Product).where(
            Product.id == product_id,
            Product.tenant_id == ctx.tenant.id,
            Product.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not prod:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRODUCT_NOT_FOUND", "message": "Produk tidak ditemukan."},
        )

    before = prod.current_stock
    new_stock = before + payload.delta
    if new_stock < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "NEGATIVE_STOCK", "message": "Stok tidak boleh kurang dari 0."},
        )

    prod.current_stock = new_stock
    db.add(prod)

    record_stock_movement(
        db,
        tenant_id=ctx.tenant.id,
        product_id=prod.id,
        created_by=ctx.user.id,
        movement_type="opname_adjustment",
        qty_delta=payload.delta,
        stock_before=before,
        stock_after=new_stock,
        reference_type="manual_adjust",
        reference_id=prod.id,
        notes=payload.notes or "Penyesuaian stok cepat",
    )
    if ctx.plan.code == "premium":
        cfg = ensure_inventory_config(db, ctx.tenant.id, prod.id)
        sync_product_stock_alert(db, ctx.tenant.id, prod, cfg)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="product.stock_adjust",
        module="product",
        entity_type="product",
        entity_id=prod.id,
        summary=f"Menyesuaikan stok '{prod.product_name}': {before} -> {new_stock} ({payload.delta:+d})",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(prod)

    cat_name = None
    if prod.category_id:
        cat_name = db.execute(
            select(Category.category_name).where(Category.id == prod.category_id)
        ).scalar_one_or_none()
    return _to_product_response(prod, cat_name)


@router.post("/{product_id}/image", response_model=ProductResponse)
async def upload_product_image(
    product_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    ctx: CurrentUserContext = Depends(require_permission("product.manage")),
    db: Session = Depends(get_db),
) -> ProductResponse:
    prod = db.execute(
        select(Product).where(
            Product.id == product_id,
            Product.tenant_id == ctx.tenant.id,
            Product.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not prod:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRODUCT_NOT_FOUND", "message": "Produk tidak ditemukan."},
        )

    if file.content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_FILE_TYPE", "message": "Format gambar harus JPG, PNG, atau WebP."},
        )

    data = await file.read()
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "FILE_TOO_LARGE", "message": "Ukuran foto produk maksimal 2 MB."},
        )

    ext = ALLOWED_IMAGE_TYPES.get(file.content_type) or Path(file.filename or "img.webp").suffix or ".webp"
    object_key = f"{ctx.tenant.id}/products/{prod.id}{ext}"
    minio_storage.upload_bytes(object_key, data, content_type=file.content_type or "image/webp")

    if prod.img_object_key and prod.img_object_key != object_key:
        minio_storage.delete_object(prod.img_object_key)

    prod.img_object_key = object_key
    db.add(prod)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="product.image_upload",
        module="product",
        entity_type="product",
        entity_id=prod.id,
        summary=f"Mengunggah foto produk '{prod.product_name}' ke MinIO",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(prod)

    cat_name = None
    if prod.category_id:
        cat_name = db.execute(
            select(Category.category_name).where(Category.id == prod.category_id)
        ).scalar_one_or_none()
    return _to_product_response(prod, cat_name)


@router.delete("/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product(
    product_id: uuid.UUID,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("product.manage")),
    db: Session = Depends(get_db),
) -> None:
    prod = db.execute(
        select(Product).where(
            Product.id == product_id,
            Product.tenant_id == ctx.tenant.id,
            Product.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not prod:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRODUCT_NOT_FOUND", "message": "Produk tidak ditemukan."},
        )
    prod.is_active = False
    prod.deleted_at = datetime.now(timezone.utc)
    db.add(prod)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="product.delete",
        module="product",
        entity_type="product",
        entity_id=prod.id,
        summary=f"Menghapus produk '{prod.product_name}'",
        ip_address=extract_client_ip(request),
    )

    db.commit()
