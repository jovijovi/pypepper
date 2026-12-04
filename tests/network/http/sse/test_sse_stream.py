from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from pypepper.network.http.sse.event import SSEEvent
from pypepper.network.http.sse.handlers import BaseSSEHandler
from pypepper.network.http.sse.interfaces import ISSEConnection, ISSEHandler
from pypepper.network.http.sse.stream import _serialize_sse_event, sse_stream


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
        "pypepper.network.http.sse.stream.config.get_yml_config",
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
    from fastapi.sse import ServerSentEvent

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
    assert any("event: connect" in chunk for chunk in chunks)
    # The private welcome event must not pollute the scoped replay ring.
    assert connection_manager.events_after("welcome-conn", scope="orders") == []
    assert "orders" not in connection_manager._event_logs
