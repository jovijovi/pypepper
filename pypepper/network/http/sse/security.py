"""SSE API key authentication helpers."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from functools import wraps
from hmac import compare_digest
from threading import Lock
from typing import Any

from fastapi import HTTPException, Request, status

from pypepper.common.config import config
from pypepper.common.log import log

_AUTH_OFF_ENV = "PYPEPPER_SSE_ALLOW_AUTH_OFF"
_AUTH_OFF_TRUTHY = frozenset({"1", "true", "yes", "on"})

_auth_disabled_warned = False
_auth_off_blocked_warned = False
_auth_warn_lock = Lock()

AUTH_OFF_BLOCKED_DETAIL = (
    "SSE authentication cannot be disabled without "
    f"{_AUTH_OFF_ENV}=1 (or true/yes/on); "
    "set sse.authentication.enabled: true and inject validKeys, "
    f"or export {_AUTH_OFF_ENV}=1 for local experiments only"
)


def _auth_off_allowed() -> bool:
    """Return True when env explicitly allows authentication.enabled: false."""
    raw = os.environ.get(_AUTH_OFF_ENV, "").strip().lower()
    return raw in _AUTH_OFF_TRUTHY


def _warn_auth_disabled_once() -> None:
    """Log once that auth-off accepts any non-empty key and is not a security boundary."""
    global _auth_disabled_warned
    with _auth_warn_lock:
        if _auth_disabled_warned:
            return
        _auth_disabled_warned = True
    log.warn(
        "sse.authentication.enabled is false and "
        f"{_AUTH_OFF_ENV} is set: any non-empty API key is accepted; "
        "rate limiting buckets by presented key and is not a security boundary. "
        "Enable authentication and inject validKeys for production."
    )


def _warn_auth_off_blocked_once() -> None:
    """Log once that auth-off was requested without the escape env."""
    global _auth_off_blocked_warned
    with _auth_warn_lock:
        if _auth_off_blocked_warned:
            return
        _auth_off_blocked_warned = True
    log.warn(
        "sse.authentication.enabled is false but "
        f"{_AUTH_OFF_ENV} is not set: rejecting requests. "
        f"Export {_AUTH_OFF_ENV}=1 to allow auth-off locally, "
        "or enable authentication and inject validKeys."
    )


def reset_auth_disabled_warning() -> None:
    """Reset one-shot auth-off warnings (tests)."""
    global _auth_disabled_warned, _auth_off_blocked_warned
    with _auth_warn_lock:
        _auth_disabled_warned = False
        _auth_off_blocked_warned = False


class SSESecurityManager:
    """SSE Security Manager (API Key authentication + fixed-window rate limiting)."""

    RATE_LIMIT_WINDOW_SECONDS = 60.0
    RATE_LIMIT_MAX_BUCKETS = 10000

    _instance: SSESecurityManager | None = None
    _init_lock = Lock()
    _rate_limit_buckets: dict[str, tuple[float, int]]
    _rate_limit_lock: Lock
    _clock: Callable[[], float]

    def __new__(cls) -> SSESecurityManager:
        with cls._init_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._rate_limit_buckets = {}
                inst._rate_limit_lock = Lock()
                inst._clock = time.monotonic
                cls._instance = inst
            return cls._instance

    def __init__(self) -> None:
        pass

    def reset_rate_limits(self) -> None:
        """Clear all in-process rate-limit buckets (tests / process reset)."""
        with self._rate_limit_lock:
            self._rate_limit_buckets.clear()

    def _validate_api_key(self, api_key: str | None) -> bool:
        """Validate API Key; returns True if valid."""
        if not api_key:
            return False

        sse_config = config.get_yml_config().sse
        if not sse_config.authentication.enabled:
            if not _auth_off_allowed():
                _warn_auth_off_blocked_once()
                return False
            _warn_auth_disabled_once()
            return True

        valid_keys = list(sse_config.authentication.validKeys or [])
        return any(compare_digest(api_key, key) for key in valid_keys if isinstance(key, str))

    def _check_rate_limit(self, client_id: str) -> bool:
        """Check fixed-window rate limit (monotonic 60s window); returns True if within limit."""
        sse_config = config.get_yml_config().sse

        if not sse_config.rateLimit.enabled:
            return True

        max_requests = int(sse_config.rateLimit.maxRequestsPerMinute)
        if max_requests <= 0:
            return False

        key = f"rate_limit:{client_id}"
        now = self._clock()
        window = self.RATE_LIMIT_WINDOW_SECONDS

        with self._rate_limit_lock:
            entry = self._rate_limit_buckets.get(key)
            if entry is None or (now - entry[0]) >= window:
                if len(self._rate_limit_buckets) >= self.RATE_LIMIT_MAX_BUCKETS:
                    expired = [k for k, (ws, _) in self._rate_limit_buckets.items() if (now - ws) >= window]
                    for k in expired:
                        del self._rate_limit_buckets[k]
                    if len(self._rate_limit_buckets) >= self.RATE_LIMIT_MAX_BUCKETS:
                        oldest_key = min(self._rate_limit_buckets, key=lambda k: self._rate_limit_buckets[k][0])
                        del self._rate_limit_buckets[oldest_key]
                self._rate_limit_buckets[key] = (now, 1)
                return True

            window_start, count = entry
            if count >= max_requests:
                return False
            # Keep original window_start so hits never extend the window.
            self._rate_limit_buckets[key] = (window_start, count + 1)
            return True

    @staticmethod
    def validate_api_key(api_key: str | None) -> bool:
        """Validate API Key (delegates to the process singleton)."""
        return sse_security._validate_api_key(api_key)

    @staticmethod
    def check_rate_limit(client_id: str) -> bool:
        """Check rate limit (delegates to the process singleton)."""
        return sse_security._check_rate_limit(client_id)


sse_security = SSESecurityManager()


def require_sse_api_key(func: Callable[..., Any]) -> Callable[..., Any]:
    """
    API Key authentication decorator

    Supports:
    1. Header: X-API-Key: your-key
    2. Header: Authorization: Bearer your-key

    Query-string API keys are rejected to avoid log/Referer leakage.

    When ``sse.authentication.enabled`` is false, requests are rejected with 503
    unless ``PYPEPPER_SSE_ALLOW_AUTH_OFF`` is set (local experiments only).

    Usage:
        @app.get('/sse')
        @require_sse_api_key
        async def sse_endpoint(request: Request):
            ...
    """

    @wraps(func)
    async def wrapper(request: Request, *args: Any, **kwargs: Any) -> Any:
        sse_config = config.get_yml_config().sse
        if not sse_config.authentication.enabled and not _auth_off_allowed():
            _warn_auth_off_blocked_once()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=AUTH_OFF_BLOCKED_DETAIL,
            )

        authorization = request.headers.get("Authorization", "")
        bearer = ""
        if authorization.lower().startswith("bearer "):
            bearer = authorization[7:].strip()

        api_key = request.headers.get("X-API-Key") or bearer or None

        # Validate API Key
        if not SSESecurityManager.validate_api_key(api_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing API key",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Rate limit check
        client_id = api_key or ""
        if not SSESecurityManager.check_rate_limit(client_id):
            max_requests = sse_config.rateLimit.maxRequestsPerMinute
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded (max {max_requests} requests/minute)",
            )

        # Store metadata in request state for later use
        request.state.api_key = api_key
        request.state.client_ip = request.client.host if request.client is not None else None

        return await func(request, *args, **kwargs)

    return wrapper
