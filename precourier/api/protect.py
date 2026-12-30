"""Request size limit, rate limit and security headers."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from typing import Any, Dict, Tuple

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

#: The historical CSV is the largest legitimate body.
MAX_BODY_BYTES = 21_000_000

_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "Cache-Control": "no-store",
}


_CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' "
        "'unsafe-inline'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'")


class _Limiter:
    """Fixed one-minute windows, per caller, in memory."""

    def __init__(self, per_minute: int) -> None:
        self._limit = per_minute
        self._lock = threading.Lock()
        self._window = 0
        self._seen: Dict[Tuple[str, str], int] = {}

    def allow(self, address: str, credential: str) -> bool:
        with self._lock:
            window = int(time.monotonic() // 60)
            if window != self._window:
                self._window, self._seen = window, {}
            # By address too, or a caller could rotate made-up keys.
            keys = [("ip", address)]
            if credential:
                keys.append(("key", hashlib.sha256(
                    credential.encode()).hexdigest()))
            for key in keys:
                self._seen[key] = self._seen.get(key, 0) + 1
            return all(self._seen[k] <= self._limit for k in keys)


def install(app: FastAPI) -> None:
    per_minute = int(os.environ.get("PRECOURIER_RATE_LIMIT_PER_MINUTE", "0"))
    limiter = _Limiter(per_minute) if per_minute > 0 else None

    def refuse(code: int, error: str, detail: str) -> JSONResponse:
        return JSONResponse({"error": error, "detail": detail,
                             "release": False, "order_id": None}, code)

    @app.middleware("http")
    async def _protect(request: Request, call_next: Any) -> Any:
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            return refuse(413, "too_large", "request body is too large")
        if request.method in ("POST", "PATCH", "PUT") and not length:
            if "chunked" in request.headers.get("transfer-encoding", ""):
                return refuse(411, "length_required", "send Content-Length")
        if limiter is not None and not request.url.path.endswith("/health"):
            if not limiter.allow(
                    request.client.host if request.client else "",
                    request.headers.get("authorization", "")):
                return refuse(429, "rate_limited", "too many requests")
        response = await call_next(request)
        # Only our own files may run. The API reference and the demo shop load
        # scripts of their own.
        if request.url.path not in ("/docs", "/shop"):
            response.headers.setdefault("Content-Security-Policy", _CSP)
        for name, value in _HEADERS.items():
            response.headers.setdefault(name, value)
        return response
