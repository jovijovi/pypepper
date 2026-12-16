from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from pypepper.network.http.sse.event import SSEEvent
from pypepper.network.http.sse.handlers import BaseSSEHandler
from pypepper.network.http.sse.interfaces import ISSEConnection, ISSEHandler
from pypepper.network.http.sse.stream import _serialize_sse_event, sse_response, sse_stream


class _MockRequest:
    def __init__(self, disconnect_after: int = 6):
        self.headers = {}
        self.state = SimpleNamespace()
        self.client = SimpleNamespace(host="testclient")
        self._disconnect_after = disconnect_after
        self._checks = 0

    async def is_disconnected(self) -> bool:
        self._checks += 1
        return self._checks > self._disconnect_after


def test_serialize_sse_event_comment_event_id_retry_and_json():
    event = SSEEvent(
        data={"a": 1},
        event="tick",
        id="e1",
        retry=1500,
        comment="keep",
    )
    text = _serialize_sse_event(event.to_server_sent_event())
    assert text.startswith(":keep\n")
    assert "event: tick\n" in text
    assert "id: e1\n" in text
    assert "retry: 1500\n" in text
    assert 'data: {"a": 1}' in text
    assert text.endswith("\n\n")


def test_serialize_sse_event_raw_data_multiline():
    event = SSEEvent(raw_data="line1\nline2")
    text = _serialize_sse_event(event.to_server_sent_event())
    assert "data: line1\n" in text
    assert "data: line2\n" in text
    assert text.endswith("\n\n")


def test_serialize_sse_event_ping():
    text = _serialize_sse_event(SSEEvent.ping().to_server_sent_event())
    assert text == ":heartbeat\n\n"


def test_stream_timeout_seconds_defaults_when_config_fails(monkeypatch):
    def boom():
        raise RuntimeError("no-config")

    monkeypatch.setattr(
        "pypepper.common.config.config.get_yml_config",
        boom,
    )
    from pypepper.network.http.sse.stream import _stream_timeout_seconds

    assert _stream_timeout_seconds() == 30.0


@pytest.mark.asyncio
async def test_sse_stream_sends_heartbeat_on_timeout(monkeypatch):
    monkeypatch.setattr(
        "pypepper.network.http.sse.stream._stream_timeout_seconds",
        lambda: 0.05,
    )
    request = _MockRequest(disconnect_after=8)
    stream = sse_stream(request, BaseSSEHandler())
    chunks: list[str] = []
    try:
        for _ in range(3):
            chunks.append(await asyncio.wait_for(anext(stream), timeout=2.0))
    finally:
        await stream.aclose()
    assert any(":heartbeat" in chunk for chunk in chunks)


@pytest.mark.asyncio
async def test_sse_stream_handler_generate_error_still_disconnects(monkeypatch):
    monkeypatch.setattr(
        "pypepper.network.http.sse.stream._stream_timeout_seconds",
        lambda: 0.05,
    )
    disconnected = asyncio.Event()

    class _BoomHandler(ISSEHandler):
        async def on_connect(self, connection: ISSEConnection) -> None:
            return None

        async def on_disconnect(self, connection: ISSEConnection) -> None:
            disconnected.set()

        async def generate_events(self, connection: ISSEConnection):
            raise RuntimeError("gen-failed")
            yield  # pragma: no cover

    request = _MockRequest(disconnect_after=3)
    stream = sse_stream(request, _BoomHandler())
    try:
        async for _chunk in stream:
            pass
    finally:
        await stream.aclose()
    assert disconnected.is_set()


def test_serialize_sse_event_empty_raw_data_emits_data_line():
    event = SSEEvent(raw_data="")
    text = _serialize_sse_event(event.to_server_sent_event())
    assert text == "data: \n\n"


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("event", "tick\ndata: injected"),
        ("id", "e1\rid: spoof"),
        ("comment", "hi\r\nevent: bad"),
    ],
)
def test_serialize_sse_event_rejects_crlf_injection(field, bad_value):
    with pytest.raises(ValueError, match="must not contain CR or LF"):
        SSEEvent(**{field: bad_value})

    raw_sse = ServerSentEvent.model_construct(**{field: bad_value})
    with pytest.raises(ValueError, match="must not contain CR or LF"):
        _serialize_sse_event(raw_sse)


@pytest.mark.asyncio
async def test_sse_stream_cancels_background_task_on_aclose():
    class _InfiniteHandler(ISSEHandler):
        def __init__(self) -> None:
            self.cancelled = False
            self.ticks = 0

        async def on_connect(self, connection: ISSEConnection) -> None:
            return None

        async def on_disconnect(self, connection: ISSEConnection) -> None:
            return None

        async def generate_events(self, connection: ISSEConnection):
            try:
                while True:
                    self.ticks += 1
                    yield SSEEvent(data={"n": self.ticks}, event="tick", id=f"t-{self.ticks}")
                    await asyncio.sleep(0.02)
            except asyncio.CancelledError:
                self.cancelled = True
                raise

    handler = _InfiniteHandler()
    request = _MockRequest(disconnect_after=100)
    stream = sse_stream(request, handler)
    first = await asyncio.wait_for(anext(stream), timeout=1.0)
    assert "event: tick" in first
    await stream.aclose()
    ticks_at_close = handler.ticks
    await asyncio.sleep(0.08)
    assert handler.cancelled is True
    assert handler.ticks == ticks_at_close


@pytest.mark.asyncio
async def test_sse_stream_disconnects_manager_when_on_disconnect_raises():
    from pypepper.network.http.sse.connection import connection_manager

    class _BadDisconnectHandler(BaseSSEHandler):
        async def on_disconnect(self, connection: ISSEConnection) -> None:
            raise RuntimeError("disconnect-hook-boom")

    request = _MockRequest(disconnect_after=1)
    stream = sse_stream(request, _BadDisconnectHandler(), connection_id="err-disc-conn")
    chunks = [chunk async for chunk in stream]
    assert chunks
    assert connection_manager.get_connection("err-disc-conn") is None


@pytest.mark.asyncio
async def test_sse_stream_exits_promptly_on_server_disconnect(monkeypatch):
    from pypepper.network.http.sse.connection import connection_manager

    monkeypatch.setattr(
        "pypepper.network.http.sse.stream._stream_timeout_seconds",
        lambda: 30.0,
    )
    request = _MockRequest(disconnect_after=100)
    stream = sse_stream(request, BaseSSEHandler(), connection_id="srv-close-conn")

    first = await asyncio.wait_for(anext(stream), timeout=1.0)
    assert "event: connect" in first

    async def _close_soon() -> None:
        await asyncio.sleep(0.03)
        await connection_manager.disconnect("srv-close-conn")

    closer = asyncio.create_task(_close_soon())
    remaining = await asyncio.wait_for(_drain(stream), timeout=1.0)
    await closer
    assert remaining == []
    assert connection_manager.get_connection("srv-close-conn") is None


async def _drain(stream) -> list[str]:
    return [chunk async for chunk in stream]


@pytest.mark.asyncio
async def test_sse_stream_replacing_connection_id_does_not_disconnect_new_connection(monkeypatch):
    from pypepper.network.http.sse.connection import connection_manager

    monkeypatch.setattr(
        "pypepper.network.http.sse.stream._stream_timeout_seconds",
        lambda: 30.0,
    )
    req1 = _MockRequest(disconnect_after=100)
    stream1 = sse_stream(req1, BaseSSEHandler(), connection_id="dup-stream-id")
    first1 = await asyncio.wait_for(anext(stream1), timeout=1.0)
    assert "event: connect" in first1

    req2 = _MockRequest(disconnect_after=100)
    stream2 = sse_stream(req2, BaseSSEHandler(), connection_id="dup-stream-id")
    first2 = await asyncio.wait_for(anext(stream2), timeout=1.0)
    assert "event: connect" in first2

    # Draining the superseded stream must NOT evict the new replacement connection.
    remaining1 = await asyncio.wait_for(_drain(stream1), timeout=1.0)
    assert remaining1 == []

    active = connection_manager.get_connection("dup-stream-id")
    assert active is not None
    assert not active.is_closed()

    await stream2.aclose()
    assert connection_manager.get_connection("dup-stream-id") is None


@pytest.mark.asyncio
async def test_base_handler_on_connect_welcome_not_recorded_in_replay_scope():
    from pypepper.network.http.sse.connection import connection_manager

    req = _MockRequest(disconnect_after=1)
    stream = sse_stream(req, BaseSSEHandler(), connection_id="welcome-conn", replay_scope="orders")
    chunks = [chunk async for chunk in stream]
    connect_chunks = [chunk for chunk in chunks if "event: connect" in chunk]
    assert connect_chunks
    # Welcome event must omit SSE id so browser Last-Event-ID is never overwritten.
    assert not any(line.startswith("id:") for chunk in connect_chunks for line in chunk.splitlines())
    # The private welcome event must not pollute the scoped replay ring.
    assert connection_manager.events_after("welcome-conn", scope="orders") == []
    assert "orders" not in connection_manager._event_logs


def test_serialize_sse_event_raw_data_preserves_trailing_newline_and_unicode_separators():
    trailing = _serialize_sse_event(SSEEvent(raw_data="line1\n").to_server_sent_event())
    assert trailing == "data: line1\ndata: \n\n"

    crlf = _serialize_sse_event(SSEEvent(raw_data="a\r\nb\r").to_server_sent_event())
    assert crlf == "data: a\ndata: b\ndata: \n\n"

    unicode_sep = _serialize_sse_event(SSEEvent(raw_data="a\u2028b\x0cc").to_server_sent_event())
    assert unicode_sep == "data: a\u2028b\x0cc\n\n"

    with pytest.raises(ValueError, match="NUL"):
        _serialize_sse_event(ServerSentEvent.model_construct(id="bad\x00id"))
    with pytest.raises(ValueError, match="non-negative int"):
        _serialize_sse_event(ServerSentEvent.model_construct(retry=-5))


@pytest.mark.asyncio
async def test_asgi_23_disconnect_shields_async_cleanup_hooks():
    from pypepper.network.http.sse.connection import connection_manager

    cleanup_steps: list[str] = []
    started = asyncio.Event()

    class _AsyncCleanupHandler(ISSEHandler):
        async def on_connect(self, connection: ISSEConnection) -> None:
            await connection.send(SSEEvent(data={"ok": 1}, event="hello"), record=False)

        async def on_disconnect(self, connection: ISSEConnection) -> None:
            await asyncio.sleep(0.02)
            cleanup_steps.append("on_disconnect")

        async def generate_events(self, connection: ISSEConnection):
            try:
                started.set()
                while True:
                    await asyncio.sleep(5)
                    yield SSEEvent(data={"n": 1})
            except asyncio.CancelledError:
                await asyncio.sleep(0.01)
                cleanup_steps.append("gen_cancelled")
                raise

    req = _MockRequest(disconnect_after=100)
    resp = EventSourceResponse(sse_stream(req, _AsyncCleanupHandler(), connection_id="asgi23-conn"))
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "method": "GET", "path": "/sse"}
    sent: list[dict] = []

    async def receive():
        await started.wait()
        await asyncio.sleep(0.02)
        return {"type": "http.disconnect"}

    async def send(msg: dict) -> None:
        sent.append(msg)

    await resp(scope, receive, send)
    assert cleanup_steps == ["gen_cancelled", "on_disconnect"]
    assert connection_manager.get_connection("asgi23-conn") is None
    assert any(m.get("type") == "http.response.start" and m.get("status") == 200 for m in sent)


def test_sse_response_headers_and_preheader_capacity_errors():
    from pypepper.network.http.sse.connection import connection_manager

    orig_total = connection_manager.MAX_CONNECTIONS
    orig_ip = connection_manager.MAX_CONNECTIONS_PER_IP
    try:
        connection_manager.MAX_CONNECTIONS = 1
        connection_manager.MAX_CONNECTIONS_PER_IP = 5

        class _FiniteHandler(BaseSSEHandler):
            async def generate_events(self, connection: ISSEConnection):
                yield SSEEvent(data={"n": 1}, event="tick", id="t1")
                while not connection._queue.empty():  # type: ignore[attr-defined]
                    await asyncio.sleep(0.005)
                await connection.disconnect()

        app = FastAPI()

        @app.get("/sse/events")
        async def events(request: Request):
            return await sse_response(request, _FiniteHandler())

        @app.get("/sse/custom")
        async def custom_headers(request: Request):
            return await sse_response(
                request,
                _FiniteHandler(),
                headers={"cache-control": "no-store", "X-Custom": "yes"},
            )

        client = TestClient(app)
        resp = client.get("/sse/events")
        assert resp.status_code == 200
        assert resp.headers.get("Cache-Control") == "no-cache"
        assert resp.headers.get("X-Accel-Buffering") == "no"
        assert "event: connect" in resp.text
        assert "event: tick" in resp.text

        resp_custom = client.get("/sse/custom")
        assert resp_custom.status_code == 200
        assert resp_custom.headers.get_list("cache-control") == ["no-store"]
        assert resp_custom.headers.get("X-Accel-Buffering") == "no"
        assert resp_custom.headers.get("X-Custom") == "yes"

        # Pre-header rejection checks (503 global cap and 429 per-IP cap).
        asyncio.run(connection_manager.connect(connection_id="occupy-1", client_ip="9.9.9.9"))
        assert client.get("/sse/events").status_code == 503

        connection_manager.MAX_CONNECTIONS = 5
        connection_manager.MAX_CONNECTIONS_PER_IP = 1
        asyncio.run(connection_manager.connect(connection_id="occupy-ip", client_ip="testclient"))
        assert client.get("/sse/events").status_code == 429
    finally:
        connection_manager.MAX_CONNECTIONS = orig_total
        connection_manager.MAX_CONNECTIONS_PER_IP = orig_ip
        asyncio.run(connection_manager.disconnect_all())


@pytest.mark.asyncio
async def test_sse_response_early_send_abort_cleans_up_connection_slot():
    from pypepper.network.http.sse.connection import connection_manager

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "method": "GET",
        "path": "/sse/abort",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "state": {},
    }

    async def receive():
        return {"type": "http.disconnect"}

    req = Request(scope, receive)
    resp = await sse_response(req, BaseSSEHandler(), connection_id="abort-before-start")
    assert connection_manager.get_connection("abort-before-start") is not None

    async def failing_send(_msg):
        raise OSError("client gone before headers")

    with pytest.raises(ClientDisconnect):
        await resp(scope, receive, failing_send)

    assert connection_manager.get_connection("abort-before-start") is None


@pytest.mark.asyncio
async def test_sse_response_asgi_23_disconnect_while_blocked_in_send_runs_cleanup():
    from pypepper.network.http.sse.connection import connection_manager

    cleanup_steps: list[str] = []
    in_send = asyncio.Event()
    never = asyncio.Event()

    class _BlockedSendHandler(ISSEHandler):
        async def on_connect(self, connection: ISSEConnection) -> None:
            await connection.send(SSEEvent(data={"ok": 1}, event="hello"), record=False)

        async def on_disconnect(self, connection: ISSEConnection) -> None:
            await asyncio.sleep(0.01)
            cleanup_steps.append("on_disconnect")

        async def generate_events(self, connection: ISSEConnection):
            try:
                while True:
                    await asyncio.sleep(5)
                    yield SSEEvent(data={"n": 1})
            except asyncio.CancelledError:
                await asyncio.sleep(0.01)
                cleanup_steps.append("gen_cancelled")
                raise

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "GET",
        "path": "/sse/blocked-send",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "state": {},
    }

    async def receive():
        await in_send.wait()
        await asyncio.sleep(0.01)
        return {"type": "http.disconnect"}

    async def blocking_send(msg: dict) -> None:
        if msg.get("type") == "http.response.body":
            in_send.set()
            await never.wait()

    req = Request(scope, receive)
    resp = await sse_response(req, _BlockedSendHandler(), connection_id="blocked-send-conn")
    await resp(scope, receive, blocking_send)

    assert cleanup_steps == ["gen_cancelled", "on_disconnect"]
    assert connection_manager.get_connection("blocked-send-conn") is None


@pytest.mark.asyncio
async def test_sse_stream_logs_warning_when_generator_cancellation_times_out(monkeypatch):
    from pypepper.common.log import log
    from pypepper.network.http.sse import stream as stream_mod

    monkeypatch.setattr(stream_mod, "_DISCONNECT_CLEANUP_TIMEOUT", 0.02)
    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a: warns.append(str(msg)))

    started = asyncio.Event()
    release = asyncio.Event()

    class _StubbornGeneratorHandler(BaseSSEHandler):
        async def generate_events(self, connection: ISSEConnection):
            try:
                started.set()
                await asyncio.sleep(5)
                yield SSEEvent(data={"never": True})
            except asyncio.CancelledError:
                await release.wait()
                raise

    req = _MockRequest(disconnect_after=100)
    stream = sse_stream(req, _StubbornGeneratorHandler(), connection_id="timeout-cancel-conn")
    assert "event: connect" in await asyncio.wait_for(anext(stream), timeout=1.0)
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await stream.aclose()
    release.set()
    await asyncio.sleep(0)
    assert any("Timed out cancelling SSE generator task" in w for w in warns)


def test_stream_timeout_seconds_reads_yml_and_handles_missing_or_errors(monkeypatch):
    from types import SimpleNamespace

    from pypepper.common.config import config
    from pypepper.network.http.sse.stream import _stream_timeout_seconds

    monkeypatch.setattr(config, "get_yml_config", lambda: None)
    assert _stream_timeout_seconds() == 30.0

    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: SimpleNamespace(sse=SimpleNamespace(streamTimeoutSeconds=12.5)),
    )
    assert _stream_timeout_seconds() == 12.5

    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: SimpleNamespace(sse=SimpleNamespace(streamTimeoutSeconds=None)),
    )
    assert _stream_timeout_seconds() == 30.0

    monkeypatch.setattr(config, "get_yml_config", lambda: SimpleNamespace())
    assert _stream_timeout_seconds() == 30.0

    # Non-positive, bool, malformed string, and non-finite streamTimeoutSeconds must not spin tight heartbeat loops.
    from pypepper.common.log import log

    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))
    for bad_timeout in (0, -2.5, False, True, "bad", float("nan"), float("inf"), float("-inf")):
        monkeypatch.setattr(
            config,
            "get_yml_config",
            lambda val=bad_timeout: SimpleNamespace(sse=SimpleNamespace(streamTimeoutSeconds=val)),
        )
        assert _stream_timeout_seconds() == 30.0
    assert any("streamTimeoutSeconds" in w for w in warns)


@pytest.mark.asyncio
async def test_sse_stream_closes_cleanly_on_timeout_after_disconnect(monkeypatch):
    from pypepper.network.http.sse.connection import connection_manager
    from pypepper.network.http.sse.stream import _stream_connection

    req = _MockRequest(disconnect_after=100)
    conn = await connection_manager.connect(connection_id="timeout-closed-race")
    try:

        async def _close_and_timeout(_timeout: float):
            conn._closed = True
            raise TimeoutError()

        monkeypatch.setattr(conn, "receive", _close_and_timeout)

        chunks: list[str] = []
        async for chunk in _stream_connection(req, BaseSSEHandler(), conn):
            chunks.append(chunk)
        assert chunks == []
        assert connection_manager.get_connection("timeout-closed-race") is None
    finally:
        await connection_manager.disconnect_all()
        connection_manager.reset()
