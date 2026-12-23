from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, get_current_user
from app.core.rate_limit import rate_limit
from app.schemas.auth import (
    AuthResponse,
    LoginRequest,
    LogoutRequest,
    MeResponse,
    RefreshRequest,
    RegisterRequest,
    TokenPairResponse,
)
from app.services.audit_service import extract_client_ip
from app.services.auth_service import (
    build_me_response,
    login_user,
    logout_user,
    refresh_access_token,
    register_tenant,
)

router = APIRouter()


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(8, 60, "auth_register"))],
)
def register(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthResponse:
    device = request.headers.get("user-agent")
    return register_tenant(
        db, payload, device_info=device, ip_address=extract_client_ip(request)
    )


@router.post(
    "/login",
    response_model=AuthResponse,
    dependencies=[Depends(rate_limit(15, 60, "auth_login"))],
)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthResponse:
    device = request.headers.get("user-agent")
    origin = (request.headers.get("origin") or "").lower()
    host = (
        (request.headers.get("x-forwarded-host") or request.headers.get("host") or "")
        .lower()
        .split(":")[0]
    )
    is_app_admin_host = "app.kioshub.my.id" in origin or host == "app.kioshub.my.id"
    return login_user(
        db,
        payload,
        device_info=device,
        require_superadmin_only=is_app_admin_host,
    )


@router.post(
    "/refresh",
    response_model=TokenPairResponse,
    dependencies=[Depends(rate_limit(30, 60, "auth_refresh"))],
)
def refresh(
    payload: RefreshRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenPairResponse:
    device = request.headers.get("user-agent")
    return refresh_access_token(db, payload.refresh_token, device_info=device)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    payload: LogoutRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> None:
    logout_user(db, payload.refresh_token, ip_address=extract_client_ip(request))


@router.get("/me", response_model=MeResponse)
def get_me(
    ctx: CurrentUserContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeResponse:
    return build_me_response(
        db=db,
        user=ctx.user,
        tenant=ctx.tenant,
        role=ctx.role,
        permissions=ctx.permissions,
        subscription=ctx.subscription,
        plan=ctx.plan,
    )
