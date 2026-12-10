from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.v1 import api_router
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.minio_client import minio_storage
from app.services.seed import seed_core_data


@asynccontextmanager
async def lifespan(app: FastAPI):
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


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix=settings.API_V1_PREFIX)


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
