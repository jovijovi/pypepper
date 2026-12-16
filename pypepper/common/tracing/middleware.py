"""Starlette/FastAPI pure-ASGI middleware that creates SERVER spans."""

from __future__ import annotations

import asyncio

from opentelemetry.propagate import extract
from opentelemetry.trace import SpanKind, Status, StatusCode
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pypepper.common.tracing.setup import get_tracer, should_record_query


class TracingMiddleware:
    """Create a SERVER span per HTTP request; propagate W3C context and attach request_id."""

    def __init__(
        self,
        app: ASGIApp,
        tracer_name: str = "pypepper.network.http",
        *,
        record_query: bool | None = None,
    ) -> None:
        self.app = app
        self._tracer_name = tracer_name
        self._record_query = record_query

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        tracer = get_tracer(self._tracer_name)
        method = str(scope.get("method", ""))
        path = str(scope.get("path", ""))
        scheme = str(scope.get("scheme", "http"))
        parent_ctx = extract(Headers(scope=scope))

        status_code: int | None = None
        unhandled_exc = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        with tracer.start_as_current_span(
            method,
            context=parent_ctx,
            kind=SpanKind.SERVER,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            if not span.is_recording():
                await self.app(scope, receive, send)
                return

            span.set_attribute("http.method", method)
            span.set_attribute("http.scheme", scheme)
            span.set_attribute("url.path", path)
            record_q = self._record_query if self._record_query is not None else should_record_query()
            if record_q:
                query_bytes = scope.get("query_string", b"")
                if query_bytes:
                    span.set_attribute("url.query", query_bytes.decode("latin-1"))

            try:
                await self.app(scope, receive, send_wrapper)
            except ClientDisconnect:
                span.set_attribute("http.client_disconnected", True)
                raise
            except asyncio.CancelledError:
                span.set_attribute("http.request_cancelled", True)
                raise
            except Exception as exc:
                unhandled_exc = True
                if status_code is None:
                    status_code = 500
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, f"{type(exc).__name__}: {exc}"))
                raise
            finally:
                route = scope.get("route")
                route_path = getattr(route, "path", None)
                if isinstance(route_path, str) and route_path:
                    root_path = str(scope.get("root_path", "") or "").rstrip("/")
                    has_root_prefix = root_path and (route_path == root_path or route_path.startswith(f"{root_path}/"))
                    full_route = route_path if has_root_prefix or not root_path else f"{root_path}{route_path}"
                    span.set_attribute("http.route", full_route)
                    span.update_name(f"{method} {full_route}")

                state = scope.get("state")
                req_id = state.get("request_id") if isinstance(state, dict) else None
                if req_id is not None:
                    span.set_attribute("request_id", str(req_id))

                if status_code is not None:
                    span.set_attribute("http.status_code", status_code)
                    if not unhandled_exc and status_code >= 500:
                        span.set_status(Status(StatusCode.ERROR))
