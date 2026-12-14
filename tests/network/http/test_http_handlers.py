import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pypepper.network.http import server
from pypepper.network.http.handlers.handlers import _sanitize_log_path, _sanitize_request_id
from pypepper.network.http.server import create_app


def test_health_and_ping_endpoints():
    app = create_app(None)
    client = TestClient(app)

    ping = client.get('/ping')
    assert ping.status_code == 200
    assert ping.text == '"pong"' or ping.json() == 'pong' or ping.text.strip('"') == 'pong'

    health = client.get('/health')
    assert health.status_code == 200
    body = health.json()
    assert body['code'] == '200'
    assert 'data' in body

    metrics = client.get('/metrics')
    assert metrics.status_code == 200
    mbody = metrics.json()
    assert 'uptime_seconds' in mbody['data']
    assert 'X-Request-ID' in metrics.headers


def test_create_app_does_not_stack_routes_across_instances():
    app1 = create_app(None)
    app2 = create_app(None)
    paths1 = [getattr(r, "path", None) for r in app1.routes]
    paths2 = [getattr(r, "path", None) for r in app2.routes]
    assert paths1.count("/health") == 1
    assert paths2.count("/health") == 1
    assert paths1.count("/ping") == 1
    assert paths1.count("/metrics") == 1


def test_module_app_stays_unregistered_and_run_uses_create_app(monkeypatch):
    """Module ``server.app`` must not accumulate routes; ``run_*`` builds a fresh app."""
    module_paths = [getattr(r, "path", None) for r in server.app.routes]
    assert "/health" not in module_paths

    create_app(None)
    module_paths_after = [getattr(r, "path", None) for r in server.app.routes]
    assert "/health" not in module_paths_after

    captured: dict = {}

    def fake_run(application, **kwargs):
        captured["app"] = application
        captured.update(kwargs)

    monkeypatch.setattr(server.uvicorn, "run", fake_run)
    server.run_without_tls(18080, None, host="127.0.0.1")
    assert captured["app"] is not server.app
    assert captured["timeout_graceful_shutdown"] == 10
    assert "forwarded_allow_ips" not in captured
    run_paths = [getattr(r, "path", None) for r in captured["app"].routes]
    assert run_paths.count("/health") == 1


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "req\rinjected",
        "req\ninjected",
        "req with space",
        "req;semi=1",
        "非ASCII",
        "a" * 129,
    ],
)
def test_request_id_middleware_rejects_unsafe_values_and_replaces_with_uuid(bad_id):
    assert _sanitize_request_id(bad_id) is None


def test_request_id_middleware_sanitizes_header_and_escapes_log_path():
    app = create_app(None)

    @app.get("/echo-id")
    def echo_id(request: Request):
        return {"request_id": request.state.request_id}

    client = TestClient(app)
    # Spaces/oversized IDs are replaced with a fresh valid UUID4.
    resp = client.get("/echo-id", headers={"X-Request-ID": "bad id with spaces"})
    assert resp.status_code == 200
    generated = resp.headers["X-Request-ID"]
    assert uuid.UUID(generated).version == 4
    assert resp.json()["request_id"] == generated

    # Bounded safe printable IDs are preserved verbatim.
    safe_id = "svc:1/req_2.3-ok"
    resp_ok = client.get("/echo-id", headers={"X-Request-ID": safe_id})
    assert resp_ok.headers["X-Request-ID"] == safe_id
    assert resp_ok.json()["request_id"] == safe_id

    assert _sanitize_log_path("/a\r\nb\x1b") == "/a\\r\\nb\\x1b"


@pytest.mark.asyncio
async def test_create_app_lifespan_disconnects_active_sse_connections():
    from pypepper.network.http.sse.connection import connection_manager

    app = create_app(None)
    conn = await connection_manager.connect(connection_id="lifespan-conn")
    assert not conn.is_closed()

    with TestClient(app) as client:
        assert client.get("/ping").status_code == 200

    assert conn.is_closed()
    assert connection_manager.get_all_connections() == []


@pytest.mark.asyncio
async def test_create_app_composes_custom_lifespan_with_sse_cleanup():
    from pypepper.network.http.sse.connection import connection_manager

    events: list[str] = []

    @asynccontextmanager
    async def custom_lifespan(_app: FastAPI):
        events.append("enter")
        yield {"custom": True}
        assert connection_manager.get_all_connections() == []
        events.append("exit")

    app = create_app(None, lifespan=custom_lifespan)
    conn = await connection_manager.connect(connection_id="composed-lifespan-conn")

    with TestClient(app) as client:
        assert client.get("/ping").status_code == 200

    assert events == ["enter", "exit"]
    assert conn.is_closed()


def test_run_without_tls_reads_custom_graceful_shutdown_and_forwarded_allow_ips(monkeypatch):
    class _Network:
        gracefulShutdownTimeoutSeconds = 25
        forwardedAllowIps = "127.0.0.1,10.0.0.0/8"

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(server.config, "get_yml_config", lambda: _Cfg())
    captured: dict = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda _app, **kw: captured.update(kw))

    server.run_without_tls(18081, None, host="127.0.0.1")
    assert captured["timeout_graceful_shutdown"] == 25
    assert captured["forwarded_allow_ips"] == "127.0.0.1,10.0.0.0/8"

    # Boolean or negative timeouts safely fall back to the default 10s.
    for invalid_timeout in (True, -5, "bad"):
        _Network.gracefulShutdownTimeoutSeconds = invalid_timeout  # type: ignore[assignment]
        captured.clear()
        server.run_without_tls(18082, None, host="127.0.0.1")
        assert captured["timeout_graceful_shutdown"] == 10
