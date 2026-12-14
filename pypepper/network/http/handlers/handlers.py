"""Default HTTP handler registration and pure-ASGI middleware."""

from __future__ import annotations

import re

from fastapi import FastAPI
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pypepper.common.log import log
from pypepper.common.utils import uuid
from pypepper.network.http.handlers.base import health, metrics, ping
from pypepper.network.http.interfaces import ITaskHandler

_REQUEST_ID_MAX_LEN = 128
_REQUEST_ID_RE = re.compile(rf"^[A-Za-z0-9._:/-]{{1,{_REQUEST_ID_MAX_LEN}}}$")


def _sanitize_request_id(raw: str | None) -> str | None:
    """Accept bounded printable request IDs; reject CR/LF, spaces, and control characters."""
    if not isinstance(raw, str) or not _REQUEST_ID_RE.fullmatch(raw):
        return None
    return raw


def _sanitize_log_path(path: str) -> str:
    """Escape ASCII control characters in request paths before logging."""
    return "".join(
        "\\r"
        if ch == "\r"
        else "\\n"
        if ch == "\n"
        else (f"\\x{ord(ch):02x}" if ord(ch) < 0x20 or ord(ch) == 0x7F else ch)
        for ch in path
    )


class RequestIdMiddleware:
    """Pure-ASGI middleware injecting sanitized X-Request-ID and access logs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_id = _sanitize_request_id(Headers(scope=scope).get("x-request-id")) or uuid.new_uuid()
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = req_id

        method = str(scope.get("method", ""))
        safe_path = _sanitize_log_path(str(scope.get("path", "")))
        status_code: int | None = None

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                MutableHeaders(scope=message)["X-Request-ID"] = req_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except BaseException:
            final_status = status_code if status_code is not None else 500
            log.request_id(req_id).info("{} {} -> {}", method, safe_path, final_status)
            raise

        if status_code is not None:
            log.request_id(req_id).info("{} {} -> {}", method, safe_path, status_code)


class BaseHandlers(ITaskHandler):
    def register_handlers(self, app: FastAPI) -> None:
        self._register_health_check(app)
        self._register_metrics_check(app)

    def use_middleware(self, app: FastAPI) -> None:
        self._use_default_middleware(app)

    @staticmethod
    def _register_health_check(app: FastAPI) -> None:
        app.get("/health")(health)
        app.get("/ping")(ping)

    @staticmethod
    def _register_metrics_check(app: FastAPI) -> None:
        app.get("/metrics")(metrics)

    def _use_default_middleware(self, app: FastAPI) -> None:
        # FastAPI 0.142+ starts its own SERVER span (renamed to ``METHOD path``)
        # whenever a TracerProvider is installed. That duplicates TracingMiddleware.
        _disable_fastapi_server_spans(app)
        # Starlette runs last-added middleware first. Tracing is outer; RequestId runs
        # inside so request_id is populated on scope["state"] before Tracing finishes.
        app.add_middleware(RequestIdMiddleware)
        from pypepper.common.tracing import is_tracing_available

        if is_tracing_available():
            from pypepper.common.tracing import TracingMiddleware

            app.add_middleware(TracingMiddleware)


def _disable_fastapi_server_spans(app: FastAPI) -> None:
    """Turn off FastAPI native HTTP tracing so only TracingMiddleware emits the SERVER span."""
    telemetry = getattr(app, "_telemetry", None)
    if isinstance(telemetry, dict):
        telemetry["tracing"] = False


base_handlers = BaseHandlers()


def register_handlers(app: FastAPI, private_handlers: ITaskHandler | None = None) -> None:
    base_handlers.register_handlers(app)
    if private_handlers:
        private_handlers.register_handlers(app)


def use_middleware(app: FastAPI, private_handlers: ITaskHandler | None = None) -> None:
    base_handlers.use_middleware(app)
    if private_handlers:
        private_handlers.use_middleware(app)
