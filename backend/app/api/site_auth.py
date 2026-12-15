"""Whole-site access protection: HTTP Basic auth in front of every /api route.

Off when SITE_PASSWORD is empty (local development). /api/health stays open
so an uptime monitor can reach it. Failed attempts are throttled per client
IP to slow down password guessing. Passwords are never logged.
"""

import base64
import binascii
import logging
import secrets
import threading
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from ..config import settings

logger = logging.getLogger(__name__)

OPEN_PATHS = {"/api/health"}
MAX_FAILURES = 10
FAILURE_WINDOW_SECONDS = 15 * 60

_failures: dict[str, deque] = defaultdict(deque)
_lock = threading.Lock()


def site_auth_enabled() -> bool:
    return bool(settings.site_password.strip())


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _recent_failures(ip: str, now: float) -> deque:
    attempts = _failures[ip]
    while attempts and now - attempts[0] > FAILURE_WINDOW_SECONDS:
        attempts.popleft()
    return attempts


def _credentials_ok(header: str | None) -> bool:
    if not header:
        return False
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic" or not encoded:
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False
    username, sep, password = decoded.partition(":")
    if not sep:
        return False
    user_ok = secrets.compare_digest(username, settings.site_username.strip())
    pass_ok = secrets.compare_digest(password, settings.site_password.strip())
    return user_ok and pass_ok


def _challenge(status_code: int, detail: str) -> JSONResponse:
    headers = {"WWW-Authenticate": 'Basic realm="AI Resource Cycle Tracker", charset="UTF-8"'}
    return JSONResponse({"detail": detail}, status_code=status_code, headers=headers)


class SiteAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            not site_auth_enabled()
            or request.method == "OPTIONS"
            or not path.startswith("/api")
            or path in OPEN_PATHS
        ):
            return await call_next(request)

        ip = _client_ip(request)
        now = time.monotonic()
        with _lock:
            if len(_recent_failures(ip, now)) >= MAX_FAILURES:
                return JSONResponse({"detail": "登录失败次数过多，请 15 分钟后再试"}, status_code=429)

        if _credentials_ok(request.headers.get("authorization")):
            return await call_next(request)

        if request.headers.get("authorization"):
            with _lock:
                _recent_failures(ip, now).append(now)
            logger.warning("site auth failed from %s on %s", ip, path)
        return _challenge(401, "需要登录")
