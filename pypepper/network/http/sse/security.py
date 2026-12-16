"""SSE API key authentication and rate-limiting helpers."""

from __future__ import annotations

import contextlib
import inspect
import os
import time
import typing
from collections import OrderedDict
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
    """SSE Security Manager (API Key authentication + O(1) fixed-window rate limiting)."""

    RATE_LIMIT_WINDOW_SECONDS = 60.0
    RATE_LIMIT_MAX_BUCKETS = 10000

    _instance: SSESecurityManager | None = None
    _init_lock = Lock()
    _rate_limit_buckets: OrderedDict[str, tuple[float, int]]
    _rate_limit_lock: Lock
    _clock: Callable[[], float]

    def __new__(cls) -> SSESecurityManager:
        with cls._init_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._rate_limit_buckets = OrderedDict()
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

    def reset(self) -> None:
        """Reset rate-limit buckets, clock callable, and warning state (tests / process reset)."""
        self.reset_rate_limits()
        self._clock = time.monotonic
        reset_auth_disabled_warning()

    def _validate_api_key(self, api_key: str | None) -> bool:
        """Validate API Key; returns True if valid."""
        if not isinstance(api_key, str) or not api_key:
            return False

        sse_config = config.require_yml_config().sse
        if not sse_config.authentication.enabled:
            if not _auth_off_allowed():
                _warn_auth_off_blocked_once()
                return False
            _warn_auth_disabled_once()
            return True

        valid_keys = list(sse_config.authentication.validKeys or [])
        # Compare UTF-8 bytes so non-ASCII header characters never raise TypeError.
        api_key_bytes = api_key.encode("utf-8")
        matched = False
        for key in valid_keys:
            if isinstance(key, str):
                matched |= compare_digest(api_key_bytes, key.encode("utf-8"))
        return matched

    def _check_rate_limit(self, client_id: str) -> bool:
        """Check fixed-window rate limit (monotonic 60s window); returns True if within limit."""
        sse_config = config.require_yml_config().sse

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
            if entry is not None and (now - entry[0]) >= window:
                del self._rate_limit_buckets[key]
                entry = None

            if entry is None:
                if len(self._rate_limit_buckets) >= self.RATE_LIMIT_MAX_BUCKETS:
                    # OrderedDict preserves creation window_start order; purge expired heads in O(1) amortized.
                    while self._rate_limit_buckets:
                        _, (head_ws, _) = next(iter(self._rate_limit_buckets.items()))
                        if (now - head_ws) < window:
                            break
                        self._rate_limit_buckets.popitem(last=False)
                    if len(self._rate_limit_buckets) >= self.RATE_LIMIT_MAX_BUCKETS and self.RATE_LIMIT_MAX_BUCKETS > 0:
                        self._rate_limit_buckets.popitem(last=False)
                self._rate_limit_buckets[key] = (now, 1)
                return True

            window_start, count = entry
            if count >= max_requests:
                return False
            # Keep original window_start and position so hits never extend the window.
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


def _authenticate_and_limit_request(request: Request) -> str:
    """Validate auth configuration, API key, and rate limit for ``request``."""
    sse_config = config.require_yml_config().sse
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

    if not SSESecurityManager.validate_api_key(api_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    client_id = api_key or ""
    if not SSESecurityManager.check_rate_limit(client_id):
        max_requests = sse_config.rateLimit.maxRequestsPerMinute
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded (max {max_requests} requests/minute)",
        )

    request.state.api_key = api_key
    request.state.client_ip = request.client.host if request.client is not None else None
    return client_id


async def verify_sse_api_key(request: Request) -> str:
    """FastAPI dependency that enforces SSE API key authentication and rate limiting."""
    return _authenticate_and_limit_request(request)


def _find_request_param_name(func: Callable[..., Any], sig: inspect.Signature) -> str | None:
    hints: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        hints = typing.get_type_hints(func)
    # Prefer explicit Request type annotations over param name so ``request: str`` cannot shadow ``req: Request``.
    for name, param in sig.parameters.items():
        ann = hints.get(name, param.annotation)
        if ann is Request or ann == "Request":
            return name
    if "request" in sig.parameters:
        return "request"
    return None


def _extract_request_arg(
    func: Callable[..., Any],
    sig: inspect.Signature,
    request_param_name: str | None,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> Request:
    if request_param_name is not None:
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        candidate = bound.arguments.get(request_param_name)
        if candidate is not None:
            return typing.cast(Request, candidate)

    for value in (*args, *kwargs.values()):
        if isinstance(value, Request) or (hasattr(value, "headers") and hasattr(value, "state")):
            return typing.cast(Request, value)

    raise TypeError(f"{func.__name__} must accept a Request parameter")


def require_sse_api_key(func: Callable[..., Any]) -> Callable[..., Any]:
    """
    API Key authentication decorator (supports arbitrary FastAPI parameter order).

    Supports:
    1. Header: X-API-Key: your-key
    2. Header: Authorization: Bearer your-key

    Query-string API keys are rejected to avoid log/Referer leakage.

    When ``sse.authentication.enabled`` is false, requests are rejected with 503
    unless ``PYPEPPER_SSE_ALLOW_AUTH_OFF`` is set (local experiments only).

    Usage:
        @app.get('/sse/{topic}')
        @require_sse_api_key
        async def sse_endpoint(topic: str, request: Request):
            ...
    """
    sig = inspect.signature(func)
    request_param_name = _find_request_param_name(func, sig)

    @wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        request = _extract_request_arg(func, sig, request_param_name, args, kwargs)
        _authenticate_and_limit_request(request)
        return await func(*args, **kwargs)

    return wrapper
