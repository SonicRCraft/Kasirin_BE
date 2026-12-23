import hashlib
import hmac
import time

from fastapi import APIRouter, HTTPException, Query, Response, status

from app.core.config import settings
from app.core.minio_client import minio_storage

router = APIRouter()


def _verify_signature(object_key: str, exp: int | None, sig: str | None) -> bool:
    if exp is None or not sig:
        return False
    if exp < int(time.time()):
        return False
    msg = f"{object_key}:{exp}".encode("utf-8")
    expected = hmac.new(settings.effective_media_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


@router.get("/object")
def read_media_object(
    key: str = Query(..., min_length=3),
    exp: int | None = Query(default=None),
    sig: str | None = Query(default=None),
) -> Response:
    """Serve stored MinIO objects cleanly to browsers without exposing credentials."""
    if ".." in key or key.startswith("/"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid object key")

    parts = key.split("/")
    category = parts[1] if len(parts) > 1 else ""
    is_private = category in ("receipts", "invoices")

    # Private prefixes require HMAC signature
    if is_private:
        if not _verify_signature(key, exp, sig):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tautan file privat tidak valid atau kedaluwarsa.",
            )

    try:
        data, content_type = minio_storage.get_object_bytes(key)
    except Exception:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Objek tidak ditemukan.")

    headers = {
        "Cache-Control": "private, no-store, max-age=0" if is_private else "public, max-age=3600",
    }
    if key.endswith(".pdf"):
        filename = parts[-1]
        headers["Content-Disposition"] = f'inline; filename="{filename}"'
    return Response(content=data, media_type=content_type, headers=headers)
