from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from pypepper.common.tracing import setup_for_tests, shutdown
from pypepper.network.http.handlers import handlers


def test_http_middleware_creates_server_span_with_request_id():
    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-test")

    app = FastAPI()
    handlers.register_handlers(app)
    handlers.use_middleware(app)

    client = TestClient(app)
    response = client.get("/health", headers={"X-Request-ID": "req-trace-1"})
    assert response.status_code == 200
    assert response.headers.get("X-Request-ID") == "req-trace-1"

    spans = exporter.get_finished_spans()
    server_spans = [s for s in spans if s.kind == SpanKind.SERVER]
    assert len(server_spans) == 1
    span = server_spans[0]
    assert span.attributes.get("http.method") == "GET"
    assert span.attributes.get("url.path") == "/health"
    assert span.attributes.get("request_id") == "req-trace-1"
    assert span.attributes.get("http.status_code") == 200

    shutdown()


def test_http_middleware_omits_query_by_default_and_records_server_error():
    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-error-test")

    app = FastAPI()

    @app.get("/boom")
    def boom():
        from fastapi.responses import JSONResponse

        return JSONResponse({"ok": False}, status_code=500)

    handlers.use_middleware(app)
    client = TestClient(app)
    response = client.get("/boom?secret=1", headers={"X-Request-ID": "req-err"})
    assert response.status_code == 500

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    span = spans[0]
    assert "url.query" not in span.attributes
    assert span.attributes.get("http.status_code") == 500
    assert span.attributes.get("request_id") == "req-err"

    shutdown()


def test_http_middleware_records_query_when_opted_in():
    from pypepper.common.tracing import TracingMiddleware

    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-query-optin")

    app = FastAPI()
    handlers._disable_fastapi_server_spans(app)

    @app.get("/items")
    def items():
        return {"ok": True}

    app.add_middleware(TracingMiddleware, record_query=True)
    client = TestClient(app)
    response = client.get("/items?x=1")
    assert response.status_code == 200

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    assert spans[0].attributes.get("url.query") == "x=1"
    shutdown()


def test_http_middleware_extracts_w3c_traceparent():
    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-w3c-test")

    app = FastAPI()
    handlers.register_handlers(app)
    handlers.use_middleware(app)

    trace_id_hex = "4bf92f3577b34da6a3ce929d0e0e4736"
    parent_span_hex = "00f067aa0ba902b7"
    client = TestClient(app)
    response = client.get(
        "/ping",
        headers={"traceparent": f"00-{trace_id_hex}-{parent_span_hex}-01"},
    )
    assert response.status_code == 200

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    span = spans[0]
    assert f"{span.context.trace_id:032x}" == trace_id_hex
    assert span.parent is not None
    assert f"{span.parent.span_id:016x}" == parent_span_hex
    shutdown()


def test_http_middleware_records_unhandled_exception():
    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-exc-test")

    app = FastAPI()

    @app.get("/raise/{item_id}")
    def raise_it(item_id: str):
        raise RuntimeError(f"explode-{item_id}")

    handlers.use_middleware(app)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/raise/42", headers={"X-Request-ID": "req-raise"})
    assert response.status_code == 500

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "GET /raise/{item_id}"
    assert span.attributes.get("http.route") == "/raise/{item_id}"
    assert span.attributes.get("request_id") == "req-raise"
    assert span.attributes.get("http.status_code") == 500
    assert span.status.status_code.name == "ERROR"
    exc_events = [evt for evt in span.events if evt.name == "exception"]
    assert len(exc_events) == 1

    shutdown()


def test_http_middleware_uses_route_template_and_low_cardinality_404():
    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-route-test")

    app = FastAPI()

    @app.get("/users/{uid}")
    def get_user(uid: str):
        return {"uid": uid}

    handlers.use_middleware(app)
    client = TestClient(app)
    assert client.get("/users/alice").status_code == 200
    assert client.get("/does-not-exist-999").status_code == 404

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 2
    matched, missing = spans
    assert matched.name == "GET /users/{uid}"
    assert matched.attributes.get("http.route") == "/users/{uid}"
    assert matched.attributes.get("url.path") == "/users/alice"
    assert missing.name == "GET"
    assert "http.route" not in missing.attributes
    assert missing.attributes.get("http.status_code") == 404

    shutdown()


def test_tracing_middleware_keeps_server_span_open_for_streaming_response():
    import asyncio

    from fastapi.responses import StreamingResponse

    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-stream-span")

    app = FastAPI()

    @app.get("/stream")
    async def stream_endpoint():
        async def gen():
            yield b"first\n"
            assert len(exporter.get_finished_spans()) == 0
            await asyncio.sleep(0.04)
            yield b"second\n"

        return StreamingResponse(gen(), media_type="text/plain")

    handlers.use_middleware(app)
    with TestClient(app) as client:
        resp = client.get("/stream")
    assert resp.status_code == 200
    assert resp.text == "first\nsecond\n"

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    assert spans[0].name == "GET /stream"
    assert (spans[0].end_time - spans[0].start_time) >= 35_000_000
    shutdown()


def test_tracing_middleware_passes_non_http_and_noop_fast_path():
    import asyncio

    from pypepper.common.tracing.middleware import TracingMiddleware

    shutdown()
    seen_scopes: list[str] = []

    async def dummy_app(scope, receive, send):
        seen_scopes.append(scope["type"])
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    mw = TracingMiddleware(dummy_app)

    async def noop_receive():
        return {"type": "lifespan.startup"}

    async def noop_send(_msg):
        return None

    asyncio.run(mw({"type": "lifespan"}, noop_receive, noop_send))
    asyncio.run(mw({"type": "http", "method": "GET", "path": "/x", "headers": []}, noop_receive, noop_send))
    assert seen_scopes == ["lifespan", "http"]


def test_tracing_middleware_root_path_segment_boundary():
    import asyncio
    from types import SimpleNamespace

    from pypepper.common.tracing.middleware import TracingMiddleware

    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="root-prefix-test")

    async def route_app(scope, _receive, send):
        scope["route"] = SimpleNamespace(path="/v10")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = TracingMiddleware(route_app)

    async def noop_receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def noop_send(_msg):
        return None

    asyncio.run(
        mw(
            {"type": "http", "method": "GET", "root_path": "/v1", "path": "/v1/v10", "headers": []},
            noop_receive,
            noop_send,
        )
    )
    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    assert spans[0].name == "GET /v1/v10"
    assert spans[0].attributes.get("http.route") == "/v1/v10"
    shutdown()


def test_http_handlers_skip_tracing_middleware_when_tracing_unavailable(monkeypatch):
    from pypepper.common.tracing import setup as tracing_setup

    monkeypatch.setattr(tracing_setup, "_HAS_OTEL", False)
    app = FastAPI()
    handlers.use_middleware(app)
    middleware_names = [m.cls.__name__ for m in app.user_middleware]
    assert "RequestIdMiddleware" in middleware_names
    assert "TracingMiddleware" not in middleware_names


def test_tracing_middleware_handles_client_disconnect_without_500_or_error_status():
    import asyncio

    from opentelemetry.trace import StatusCode
    from starlette.requests import ClientDisconnect

    from pypepper.common.tracing.middleware import TracingMiddleware

    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-client-disconnect")

    async def disconnecting_app(_scope, _receive, _send):
        raise ClientDisconnect()

    mw = TracingMiddleware(disconnecting_app)

    async def noop_receive():
        return {"type": "http.disconnect"}

    async def noop_send(_msg):
        return None

    with pytest.raises(ClientDisconnect):
        asyncio.run(mw({"type": "http", "method": "POST", "path": "/upload", "headers": []}, noop_receive, noop_send))

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    span = spans[0]
    assert span.attributes.get("http.client_disconnected") is True
    assert "http.status_code" not in span.attributes
    assert span.status.status_code == StatusCode.UNSET
    assert [e for e in span.events if e.name == "exception"] == []
    shutdown()


def test_tracing_middleware_handles_cancelled_error_pre_and_post_response_start():
    import asyncio

    from opentelemetry.trace import StatusCode

    from pypepper.common.tracing.middleware import TracingMiddleware

    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-cancelled")

    async def cancel_before_headers(_scope, _receive, _send):
        raise asyncio.CancelledError()

    async def cancel_after_200(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise asyncio.CancelledError()

    async def noop_receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def noop_send(_msg):
        return None

    mw_pre = TracingMiddleware(cancel_before_headers)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            mw_pre({"type": "http", "method": "GET", "path": "/sse/pre", "headers": []}, noop_receive, noop_send)
        )

    mw_post = TracingMiddleware(cancel_after_200)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            mw_post({"type": "http", "method": "GET", "path": "/sse/post", "headers": []}, noop_receive, noop_send)
        )

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 2
    pre_span, post_span = spans
    assert pre_span.attributes.get("http.request_cancelled") is True
    assert "http.status_code" not in pre_span.attributes
    assert pre_span.status.status_code == StatusCode.UNSET

    assert post_span.attributes.get("http.request_cancelled") is True
    assert post_span.attributes.get("http.status_code") == 200
    assert post_span.status.status_code == StatusCode.UNSET
    shutdown()


def test_tracing_middleware_with_max_body_size_records_413_and_request_id():
    from opentelemetry.trace import StatusCode
    from starlette.requests import Request as StarletteRequest

    from pypepper.network.http.server import create_app

    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="http-max-body")

    app = create_app(None, max_body_size=4)

    @app.post("/upload-limit")
    async def upload_limit(request: StarletteRequest):
        return {"size": len(await request.body())}

    client = TestClient(app)
    resp = client.post("/upload-limit", content=b"12345", headers={"X-Request-ID": "req-413"})
    assert resp.status_code == 413
    assert resp.headers.get("X-Request-ID") == "req-413"

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    span = spans[0]
    assert span.attributes.get("http.status_code") == 413
    assert span.attributes.get("request_id") == "req-413"
    assert span.status.status_code == StatusCode.UNSET
    assert [e for e in span.events if e.name == "exception"] == []
    shutdown()
