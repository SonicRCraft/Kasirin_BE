from collections import defaultdict, deque
import threading
import time

from fastapi import HTTPException, Request, status

from app.services.audit_service import extract_client_ip

_LOCK = threading.Lock()
_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


def rate_limit(max_requests: int, window_seconds: int, key_prefix: str):
    """FastAPI dependency factory for simple in-memory sliding-window rate limiting."""

    def _limiter(request: Request) -> None:
        client_ip = extract_client_ip(request) or "unknown"
        bucket_key = f"{key_prefix}:{client_ip}"
        now = time.monotonic()
        cutoff = now - window_seconds

        with _LOCK:
            q = _BUCKETS[bucket_key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= max_requests:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "code": "RATE_LIMITED",
                        "message": "Terlalu banyak percobaan dari alamat IP Anda. Silakan tunggu sebentar lalu coba lagi.",
                    },
                )
            q.append(now)

    return _limiter
