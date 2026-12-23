from datetime import datetime, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, get_tenant_seat_quota, require_permission
from app.core.security import hash_password
from app.models.auth import Role, User
from app.schemas.tenant_user import (
    RoleResponse,
    SeatQuotaResponse,
    UserCreateRequest,
    UserItemResponse,
    UserListResponse,
    UserUpdateRequest,
)
from app.services.audit_service import extract_client_ip, record_audit_log

router = APIRouter()
roles_router = APIRouter()


def _quota_to_schema(q) -> SeatQuotaResponse:
    return SeatQuotaResponse(
        plan_code=q.plan.code,
        plan_name=q.plan.name,
        base_max_users=q.base_max_users,
        addon_users=q.addon_users,
        effective_max_users=q.effective_max_users,
        active_users=q.active_users,
        remaining_slots=q.remaining_slots,
    )


def _user_to_schema(u: User, r: Role) -> UserItemResponse:
    return UserItemResponse(
        id=u.id,
        username=u.username,
        email=u.email,
        full_name=u.full_name,
        phone=u.phone,
        address=u.address,
        is_active=u.is_active,
        role_code=r.code,
        role_name=r.role_name,
        last_login_at=u.last_login_at,
        created_at=u.created_at,
    )


@roles_router.get("", response_model=list[RoleResponse])
def list_roles(
    ctx: CurrentUserContext = Depends(require_permission("user.manage")),
    db: Session = Depends(get_db),
) -> list[RoleResponse]:
    roles = db.execute(
        select(Role).where(Role.tenant_id == ctx.tenant.id).order_by(Role.created_at.asc())
    ).scalars().all()
    is_premium = ctx.plan.code == "premium"
    return [
        RoleResponse(
            id=r.id,
            code=r.code,
            role_name=r.role_name,
            description=r.description,
            is_system=r.is_system,
        )
        for r in roles
        if is_premium or r.code != "admin_gudang"
    ]


@router.get("", response_model=UserListResponse)
def list_users(
    ctx: CurrentUserContext = Depends(require_permission("user.manage")),
    db: Session = Depends(get_db),
) -> UserListResponse:
    rows = db.execute(
        select(User, Role)
        .join(Role, User.role_id == Role.id)
        .where(User.tenant_id == ctx.tenant.id, User.deleted_at.is_(None))
        .order_by(User.created_at.asc())
    ).all()
    quota = get_tenant_seat_quota(db, ctx.tenant.id)
    return UserListResponse(
        items=[_user_to_schema(u, r) for u, r in rows],
        quota=_quota_to_schema(quota),
    )


@router.post("", response_model=UserItemResponse, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("user.manage")),
    db: Session = Depends(get_db),
) -> UserItemResponse:
    quota = get_tenant_seat_quota(db, ctx.tenant.id)

    if payload.role_code == "admin_gudang" and quota.plan.code != "premium":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FEATURE_LOCKED_PREMIUM",
                "message": "Role Admin Gudang hanya tersedia pada Paket Premium.",
            },
        )

    if quota.active_users >= quota.effective_max_users:
        limit_msg = (
            f"Kuota user aktif Free Trial sudah penuh ({quota.active_users}/{quota.effective_max_users}). "
            "Beli Paket Reguler atau Premium untuk menambah lebih banyak user."
            if ctx.subscription.status == "trialing"
            else (
                f"Kuota user aktif sudah penuh ({quota.active_users}/{quota.effective_max_users}). "
                "Beli Add-On User atau nonaktifkan akun lama."
            )
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "USER_LIMIT_REACHED",
                "message": limit_msg,
                "active_users": quota.active_users,
                "effective_max_users": quota.effective_max_users,
            },
        )

    role = db.execute(
        select(Role).where(Role.tenant_id == ctx.tenant.id, Role.code == payload.role_code)
    ).scalar_one_or_none()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ROLE_NOT_FOUND", "message": "Role tidak ditemukan."},
        )

    uname = payload.username.strip().lower()
    email = payload.email.strip().lower()
    dup = db.execute(
        select(User.id).where(
            User.tenant_id == ctx.tenant.id,
            User.deleted_at.is_(None),
            or_(User.username == uname, User.email == email),
        )
    ).first()
    if dup:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "USER_ALREADY_EXISTS", "message": "Username atau email sudah digunakan di toko ini."},
        )

    user = User(
        tenant_id=ctx.tenant.id,
        role_id=role.id,
        username=uname,
        email=email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        phone=payload.phone,
        address=payload.address,
        is_active=True,
    )
    db.add(user)
    db.flush()

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="user.create",
        module="user",
        entity_type="user",
        entity_id=user.id,
        summary=f"Menambahkan user '{user.full_name}' dengan role {role.role_name}",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(user)
    return _user_to_schema(user, role)


@router.patch("/{user_id}", response_model=UserItemResponse)
def update_user(
    user_id: uuid.UUID,
    payload: UserUpdateRequest,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("user.manage")),
    db: Session = Depends(get_db),
) -> UserItemResponse:
    row = db.execute(
        select(User, Role)
        .join(Role, User.role_id == Role.id)
        .where(
            User.id == user_id,
            User.tenant_id == ctx.tenant.id,
            User.deleted_at.is_(None),
        )
    ).first()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "USER_NOT_FOUND", "message": "User tidak ditemukan."},
        )

    user, current_role = row
    quota = get_tenant_seat_quota(db, ctx.tenant.id)

    if payload.is_active is True and not user.is_active:
        if quota.active_users >= quota.effective_max_users:
            reactivate_msg = (
                "Kuota user aktif Free Trial sudah penuh (maksimal 3 user). Beli Paket Reguler atau Premium untuk menambah slot user."
                if ctx.subscription.status == "trialing"
                else "Kuota user aktif penuh. Beli Add-On User terlebih dahulu."
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "USER_LIMIT_REACHED",
                    "message": reactivate_msg,
                },
            )

    if payload.is_active is False and user.id == ctx.user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "CANNOT_DEACTIVATE_SELF", "message": "Anda tidak dapat menonaktifkan akun sendiri."},
        )

    if payload.role_code and payload.role_code != current_role.code:
        if payload.role_code == "admin_gudang" and quota.plan.code != "premium":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "FEATURE_LOCKED_PREMIUM", "message": "Role Admin Gudang hanya untuk Paket Premium."},
            )
        new_role = db.execute(
            select(Role).where(Role.tenant_id == ctx.tenant.id, Role.code == payload.role_code)
        ).scalar_one_or_none()
        if not new_role:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "ROLE_NOT_FOUND", "message": "Role tidak valid."},
            )
        user.role_id = new_role.id
        current_role = new_role

    if payload.full_name is not None:
        user.full_name = payload.full_name.strip()
    if payload.phone is not None:
        user.phone = payload.phone
    if payload.address is not None:
        user.address = payload.address
    if payload.is_active is not None:
        user.is_active = payload.is_active
    if payload.password:
        user.password_hash = hash_password(payload.password)

    db.add(user)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="user.update",
        module="user",
        entity_type="user",
        entity_id=user.id,
        summary=f"Memperbarui akun '{user.full_name}' (aktif={user.is_active}, role={current_role.code})",
        ip_address=extract_client_ip(request),
    )

    db.commit()
    db.refresh(user)
    return _user_to_schema(user, current_role)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: uuid.UUID,
    request: Request,
    ctx: CurrentUserContext = Depends(require_permission("user.manage")),
    db: Session = Depends(get_db),
) -> None:
    if user_id == ctx.user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "CANNOT_DELETE_SELF", "message": "Tidak dapat menghapus akun yang sedang login."},
        )

    user = db.execute(
        select(User).where(
            User.id == user_id,
            User.tenant_id == ctx.tenant.id,
            User.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "USER_NOT_FOUND", "message": "User tidak ditemukan."},
        )

    user.is_active = False
    user.deleted_at = datetime.now(timezone.utc)
    db.add(user)

    record_audit_log(
        db,
        tenant_id=ctx.tenant.id,
        actor_id=ctx.user.id,
        actor_name=ctx.user.full_name,
        actor_role=ctx.role.code,
        action="user.delete",
        module="user",
        entity_type="user",
        entity_id=user.id,
        summary=f"Menghapus akun user '{user.full_name}'",
        ip_address=extract_client_ip(request),
    )

    db.commit()
