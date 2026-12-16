import asyncio
import contextlib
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

    ping = client.get("/ping")
    assert ping.status_code == 200
    assert ping.text == '"pong"' or ping.json() == "pong" or ping.text.strip('"') == "pong"

    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["code"] == "200"
    assert "data" in body

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    mbody = metrics.json()
    assert "uptime_seconds" in mbody["data"]
    assert "X-Request-ID" in metrics.headers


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


def test_metrics_compatibility_toggle_auth_and_monotonic_uptime(monkeypatch):
    from types import SimpleNamespace

    from pypepper.common.config import config
    from pypepper.network.http.handlers import base as handlers_base
    from pypepper.network.http.sse.connection import connection_manager

    app = create_app(None)
    client = TestClient(app)

    # Disabled metrics -> 404 while /health and /ping remain 200.
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: SimpleNamespace(network=SimpleNamespace(metrics=SimpleNamespace(enabled=False))),
    )
    assert client.get("/metrics").status_code == 404
    assert client.get("/health").status_code == 200

    # requireAuth: true with empty, scalar str, or non-sequence validKeys -> fail-closed 503.
    for bad_keys in ([], "secret", 123):
        monkeypatch.setattr(
            config,
            "get_yml_config",
            lambda keys=bad_keys: SimpleNamespace(
                network=SimpleNamespace(metrics=SimpleNamespace(enabled=True, requireAuth=True, validKeys=keys))
            ),
        )
        assert client.get("/metrics", headers={"X-API-Key": "s"}).status_code == 503

    # requireAuth: true with validKeys -> rejects bad/missing key with 401 and accepts valid key
    # (non-string/empty entries in validKeys are safely ignored).
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: SimpleNamespace(
            network=SimpleNamespace(
                metrics=SimpleNamespace(enabled=True, requireAuth=True, validKeys=["", 123, "m-secret"])
            )
        ),
    )
    unauth = client.get("/metrics")
    assert unauth.status_code == 401
    assert unauth.headers.get("WWW-Authenticate") == "Bearer"
    assert client.get("/metrics", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/metrics", headers={"X-API-Key": "m-secret"}).status_code == 200

    # Monotonic uptime never goes negative even if wall clock jumps backwards, and survives stats errors.
    monkeypatch.setattr(handlers_base.time, "time", lambda: 0.0)
    monkeypatch.setattr(handlers_base.time, "monotonic", lambda: handlers_base._PROCESS_START + 2.5)
    monkeypatch.setattr(connection_manager, "get_stats", lambda: (_ for _ in ()).throw(RuntimeError("stats fail")))
    ok = client.get("/metrics", headers={"Authorization": "Bearer m-secret"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["data"]["uptime_seconds"] == 2.5
    assert "sse" not in body["data"]


def test_network_proxy_headers_wildcard_warning_and_limits(monkeypatch):
    from pypepper.common.log import log

    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))

    class _Network:
        gracefulShutdownTimeoutSeconds = 12
        proxyHeaders = True
        forwardedAllowIps = "*"
        limitConcurrency = 64
        h11MaxIncompleteEventSize = 8192
        maxBodySizeBytes = 1024

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(server.config, "get_yml_config", lambda: _Cfg())
    captured: dict = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda _app, **kw: captured.update(kw))

    server.run_without_tls(18083, None, host="127.0.0.1")
    assert captured["proxy_headers"] is True
    assert captured["forwarded_allow_ips"] == "*"
    assert captured["limit_concurrency"] == 64
    assert captured["h11_max_incomplete_event_size"] == 8192
    assert sum("forwardedAllowIps" in w for w in warns) == 1

    # List wildcard also warns, whereas disabling proxyHeaders suppresses forwarded warning.
    warns.clear()
    _Network.forwardedAllowIps = ["10.0.0.1", "*"]  # type: ignore[assignment]
    server.serve_app(create_app(None), host="127.0.0.1", port=18084)
    assert sum("forwardedAllowIps" in w for w in warns) == 1

    warns.clear()
    _Network.proxyHeaders = False
    _Network.limitConcurrency = True  # type: ignore[assignment]
    _Network.h11MaxIncompleteEventSize = "not-an-int"  # type: ignore[assignment]
    _Network.forwardedAllowIps = 123  # type: ignore[assignment]
    assert server._contains_wildcard_forwarded_ip(123) is False
    captured.clear()
    server.run_without_tls(18085, None, host="127.0.0.1")
    assert captured["proxy_headers"] is False
    assert "limit_concurrency" not in captured
    assert "h11_max_incomplete_event_size" not in captured
    assert warns == []


@pytest.mark.asyncio
async def test_max_body_size_middleware_enforces_limit_for_declared_and_streamed_bodies():
    from starlette.requests import Request as StarletteRequest

    app = create_app(None, max_body_size=8)

    @app.post("/echo-body")
    async def echo_body(request: StarletteRequest):
        data = await request.body()
        return {"len": len(data)}

    client = TestClient(app)
    assert client.post("/echo-body", content=b"12345678").json() == {"len": 8}

    too_big = client.post("/echo-body", content=b"123456789")
    assert too_big.status_code == 413
    assert "Content Too Large" in too_big.text

    # Streamed request without valid Content-Length exceeding max_body_size also returns 413.
    sent: list[dict] = []
    chunks = iter(
        [
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"67890", "more_body": False},
        ]
    )

    async def fake_receive():
        return next(chunks, {"type": "http.disconnect"})

    async def fake_send(msg: dict) -> None:
        sent.append(msg)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "method": "POST",
        "path": "/echo-body",
        "raw_path": b"/echo-body",
        "query_string": b"",
        "headers": [(b"content-length", b"not-an-int")],
        "scheme": "http",
    }
    await app(scope, fake_receive, fake_send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 413

    # Invalid non-positive or boolean max_body_size is safely ignored rather than blocking POSTs.
    unbounded_app = create_app(None, max_body_size=0)
    assert unbounded_app.max_body_size is None
    assert create_app(None, max_body_size=True).max_body_size is None


def test_serve_uvicorn_runs_graceful_server_when_unmocked(monkeypatch):
    created: list[object] = []

    class _FakeServer:
        def __init__(self, *, config):
            self.config = config
            self.started = True
            created.append(self)

        def run(self) -> None:
            pass

    monkeypatch.setattr(server, "_ORIG_UVICORN_RUN", server.uvicorn.run)
    monkeypatch.setattr(server, "_GracefulSSEServer", _FakeServer)
    app = create_app(None)
    server._serve_uvicorn(app, host="127.0.0.1", port=18090)
    assert len(created) == 1

    class _FailStartServer(_FakeServer):
        def __init__(self, *, config):
            super().__init__(config=config)
            self.started = False

    monkeypatch.setattr(server, "_GracefulSSEServer", _FailStartServer)
    with pytest.raises(SystemExit) as exc_info:
        server._serve_uvicorn(app, host="127.0.0.1", port=18091)
    assert exc_info.value.code == server._STARTUP_FAILURE


@pytest.mark.asyncio
async def test_graceful_sse_server_shutdown_calls_super_when_disconnect_fails(monkeypatch):
    import uvicorn

    super_calls: list[object] = []

    async def fake_super_shutdown(self, sockets=None):
        super_calls.append(sockets)

    async def failing_disconnect():
        raise RuntimeError("boom during sse drain")

    monkeypatch.setattr(uvicorn.Server, "shutdown", fake_super_shutdown)
    monkeypatch.setattr(server, "_disconnect_all_sse", failing_disconnect)

    srv = server._GracefulSSEServer(config=uvicorn.Config(create_app(None), host="127.0.0.1", port=0))
    await srv.shutdown(sockets=[])
    assert super_calls == [[]]


@pytest.mark.asyncio
async def test_real_uvicorn_graceful_shutdown_drains_active_sse_before_timeout(monkeypatch):
    import signal
    import socket
    import time

    import httpx2

    from pypepper.network.http.sse.connection import connection_manager
    from pypepper.network.http.sse.event import SSEEvent
    from pypepper.network.http.sse.interfaces import ISSEConnection, ISSEHandler
    from pypepper.network.http.sse.stream import sse_response

    disconnected = asyncio.Event()

    class _LongStreamHandler(ISSEHandler):
        async def on_connect(self, connection: ISSEConnection) -> None:
            await connection.send(SSEEvent(data={"ok": True}, event="ready"), record=False)

        async def on_disconnect(self, connection: ISSEConnection) -> None:
            disconnected.set()

        async def generate_events(self, connection: ISSEConnection):
            while not connection.is_closed():
                await asyncio.sleep(30.0)
                yield SSEEvent(data={"never": True})

    # Configure a 10s graceful shutdown timeout to prove we do NOT stall for 10s.
    monkeypatch.setattr(
        server.config,
        "get_yml_config",
        lambda: type("_Cfg", (), {"network": type("_Net", (), {"gracefulShutdownTimeoutSeconds": 10})()})(),
    )

    app = create_app(None)

    @app.get("/sse/live-shutdown")
    async def sse_live_shutdown(request: Request):
        return await sse_response(request, _LongStreamHandler(), connection_id="live-shutdown-sse")

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        port = sock.getsockname()[1]

        reraised: list[int] = []
        orig_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, lambda sig, _frame: reraised.append(sig))
        try:
            srv = server.create_server(app, host="127.0.0.1", port=port, log_level="warning")
            serve_task = asyncio.create_task(srv.serve(sockets=[sock]))
            try:
                for _ in range(50):
                    if srv.started or serve_task.done():
                        break
                    await asyncio.sleep(0.02)
                assert srv.started is True

                async with (
                    httpx2.AsyncClient() as client,
                    client.stream("GET", f"http://127.0.0.1:{port}/sse/live-shutdown", timeout=5.0) as resp,
                ):
                    assert resp.status_code == 200
                    lines_iter = resp.aiter_lines()
                    first_chunk = ""
                    for _ in range(10):
                        line = await asyncio.wait_for(anext(lines_iter), timeout=2.0)
                        first_chunk += line + "\n"
                        if "ready" in first_chunk:
                            break
                    assert "event: ready" in first_chunk

                    started_shutdown = time.monotonic()
                    srv.handle_exit(signal.SIGTERM, None)

                    # Consume remaining stream until clean EOF from server closing SSE.
                    with contextlib.suppress(httpx2.HTTPError, StopAsyncIteration):
                        async for _line in lines_iter:
                            pass

                await asyncio.wait_for(serve_task, timeout=3.0)
                elapsed = time.monotonic() - started_shutdown
                # Must drain promptly (well under the configured 10s timeout_graceful_shutdown).
                assert elapsed < 3.0
                assert disconnected.is_set() is True
                assert connection_manager.get_all_connections() == []
                assert reraised == [signal.SIGTERM]
            finally:
                if not serve_task.done():
                    srv.should_exit = True
                    await asyncio.wait_for(serve_task, timeout=3.0)
        finally:
            signal.signal(signal.SIGTERM, orig_sigterm)
    finally:
        sock.close()
