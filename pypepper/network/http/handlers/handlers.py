"""Default HTTP handler registration and middleware."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from pypepper.common.log import log
from pypepper.common.utils import uuid
from pypepper.network.http.handlers.base import health, metrics, ping
from pypepper.network.http.interfaces import ITaskHandler


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Inject X-Request-ID and emit a basic access log line."""

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        req_id = request.headers.get("X-Request-ID") or uuid.new_uuid()
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        log.request_id(req_id).info(f"{request.method} {request.url.path} -> {response.status_code}")
        return response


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
        # inside the span so request_id is available after call_next.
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
