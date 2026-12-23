from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.v1 import api_router
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.minio_client import minio_storage
from app.services.seed import seed_core_data


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.validate_production_security()

    # Ensure core permissions & subscription plans exist on startup
    db = SessionLocal()
    try:
        seed_core_data(db)
    except Exception:
        pass
    finally:
        db.close()

    try:
        minio_storage.ensure_bucket()
    except Exception:
        pass
    yield


is_prod = settings.APP_ENV.lower() == "production"

app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if is_prod else "/docs",
    redoc_url=None if is_prod else "/redoc",
    openapi_url=None if is_prod else "/openapi.json",
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_origin_regex=settings.CORS_ORIGIN_REGEX or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix=settings.API_V1_PREFIX)


@app.get("/health/live")
def health_live() -> dict:
    return {"status": "alive"}


@app.get("/health/ready")
def health_ready():
    db_ok = False
    minio_ok = False

    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    finally:
        db.close()

    try:
        minio_ok = minio_storage.ensure_bucket()
    except Exception:
        minio_ok = False

    payload = {
        "status": "ready" if (db_ok and minio_ok) else "not_ready",
        "postgres": db_ok,
        "minio": minio_ok,
    }
    if not (db_ok and minio_ok):
        return JSONResponse(status_code=503, content=payload)
    return payload


@app.get("/health")
def health_check() -> dict:
    db_ok = False
    minio_ok = False
    db_error = None
    minio_error = None

    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        db_error = str(exc)
    finally:
        db.close()

    try:
        minio_ok = minio_storage.ensure_bucket()
    except Exception as exc:
        minio_error = str(exc)

    return {
        "status": "ok" if (db_ok and minio_ok) else "degraded",
        "postgres": {"ok": db_ok, "error": db_error},
        "minio": {"ok": minio_ok, "bucket": settings.MINIO_BUCKET_NAME, "error": minio_error},
    }
