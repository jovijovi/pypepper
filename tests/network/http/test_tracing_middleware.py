from __future__ import annotations

from fastapi import FastAPI
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind
from fastapi.testclient import TestClient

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

    @app.get("/raise")
    def raise_it():
        raise RuntimeError("explode")

    handlers.use_middleware(app)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/raise", headers={"X-Request-ID": "req-raise"})
    assert response.status_code == 500

    spans = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert len(spans) == 1
    assert spans[0].status.status_code.name == "ERROR"

    shutdown()


def test_http_handlers_skip_tracing_middleware_when_tracing_unavailable(monkeypatch):
    from pypepper.common.tracing import setup as tracing_setup

    monkeypatch.setattr(tracing_setup, "_HAS_OTEL", False)
    app = FastAPI()
    handlers.use_middleware(app)
    middleware_names = [m.cls.__name__ for m in app.user_middleware]
    assert "RequestIdMiddleware" in middleware_names
    assert "TracingMiddleware" not in middleware_names
