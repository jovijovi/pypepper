"""SSE streaming response helpers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from types import MappingProxyType
from typing import Final

import anyio
from fastapi import HTTPException, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from starlette.types import Receive, Scope, Send

from pypepper.common import system
from pypepper.common.config import config
from pypepper.common.log import log
from pypepper.network.http.sse.connection import (
    SSEConnection,
    SSEConnectionLimitError,
    connection_manager,
)
from pypepper.network.http.sse.event import (
    SSEEvent,
    validate_sse_id,
    validate_sse_retry,
    validate_sse_single_line,
)
from pypepper.network.http.sse.interfaces import ISSEHandler

_DISCONNECT_CLEANUP_TIMEOUT: Final[float] = 5.0
_RAW_DATA_LINE_SPLIT_RE = re.compile(r"\r\n|\r|\n")

DEFAULT_SSE_HEADERS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    }
)


def _stream_timeout_seconds() -> float:
    try:
        yml = config.get_yml_config()
        if yml is None:
            return 30.0
        value = yml.sse.streamTimeoutSeconds
        return float(value) if value is not None else 30.0
    except Exception:
        return 30.0


def _serialize_sse_event(event: ServerSentEvent) -> str:
    """
    Serialize ServerSentEvent to SSE format string

    SSE format:
    event: event_type
    id: event_id
    retry: milliseconds
    data: json_data
    :comment

    :param event: ServerSentEvent object
    :return: SSE formatted string
    """
    lines = []

    if event.comment is not None:
        validate_sse_single_line("comment", event.comment)
        if event.comment:
            lines.append(f":{event.comment}")

    if event.event is not None:
        validate_sse_single_line("event", event.event)
        if event.event:
            lines.append(f"event: {event.event}")

    if event.id is not None:
        validate_sse_id(event.id)
        if event.id:
            lines.append(f"id: {event.id}")

    if event.retry is not None:
        validate_sse_retry(event.retry)
        lines.append(f"retry: {event.retry}")

    if event.raw_data is not None:
        # Split strictly on CR/LF (\r\n, \r, \n) so trailing newlines and U+2028/U+000C are preserved.
        for line in _RAW_DATA_LINE_SPLIT_RE.split(event.raw_data):
            lines.append(f"data: {line}")
    elif event.data is not None:
        # JSON mode: serialize data
        data_str = json.dumps(event.data, ensure_ascii=False)
        lines.append(f"data: {data_str}")

    # SSE spec: events are separated by double newline
    return "\n".join(lines) + "\n\n"


async def _connect_from_request(
    request: Request,
    connection_id: str | None,
    replay_scope: str | None,
) -> SSEConnection:
    last_event_id = request.headers.get("Last-Event-ID")
    client_host = request.client.host if request.client is not None else None
    client_ip = getattr(request.state, "client_ip", client_host)
    api_key = getattr(request.state, "api_key", None)
    return await connection_manager.connect(
        connection_id=connection_id,
        last_event_id=last_event_id,
        client_ip=client_ip,
        api_key=api_key,
        replay_scope=replay_scope,
    )


async def _stream_connection(
    request: Request,
    handler: ISSEHandler,
    connection: SSEConnection,
) -> AsyncGenerator[str, None]:
    """Drive an established ``SSEConnection`` and shield async cleanup under ASGI cancellation."""
    event_gen_task: asyncio.Task[None] | None = None
    try:
        await handler.on_connect(connection)
        event_gen_task = asyncio.create_task(_consume_handler_events(handler, connection))

        while not connection.is_closed() and not system.is_shutting_down() and not await request.is_disconnected():
            try:
                item = await connection.receive(timeout=_stream_timeout_seconds())
                if item is None:
                    break

                sse_event = item.to_server_sent_event()
                yield _serialize_sse_event(sse_event)

            except TimeoutError:
                if connection.is_closed() or system.is_shutting_down():
                    break
                sse_event = SSEEvent.ping().to_server_sent_event()
                yield _serialize_sse_event(sse_event)
                continue

            except Exception as e:
                log.error(f"SSE stream error: {e}")
                break

    finally:
        # Shield cleanup so ASGI 2.3 CancelScope teardown does not abort async disconnect hooks.
        with anyio.CancelScope(shield=True):
            try:
                if event_gen_task is not None and not event_gen_task.done():
                    event_gen_task.cancel()
                    try:
                        with anyio.move_on_after(_DISCONNECT_CLEANUP_TIMEOUT, shield=True) as task_scope:
                            await asyncio.shield(event_gen_task)
                        if task_scope.cancelled_caught:
                            log.warn(f"Timed out cancelling SSE generator task: id={connection.connection_id}")
                    except (asyncio.CancelledError, Exception):
                        pass

                try:
                    with anyio.move_on_after(_DISCONNECT_CLEANUP_TIMEOUT, shield=True) as disc_scope:
                        await handler.on_disconnect(connection)
                    if disc_scope.cancelled_caught:
                        log.warn(f"Timed out running SSE on_disconnect: id={connection.connection_id}")
                except Exception as exc:
                    log.error(f"SSE on_disconnect error: id={connection.connection_id}, error={exc}")
            finally:
                await connection_manager.disconnect(connection.connection_id, expected=connection)


async def sse_stream(
    request: Request,
    handler: ISSEHandler,
    connection_id: str | None = None,
    replay_scope: str | None = None,
) -> AsyncIterator[str]:
    """
    SSE stream generator

    Yields SSE-formatted strings ready for transmission.

    :param request: FastAPI Request object
    :param handler: SSE handler
    :param connection_id: Connection ID (optional, auto-generate if None)
    :param replay_scope: Isolated Last-Event-ID replay bucket (None disables shared replay)
    :return: AsyncIterator of SSE-formatted strings
    """
    connection = await _connect_from_request(request, connection_id, replay_scope)
    async with contextlib.aclosing(_stream_connection(request, handler, connection)) as stream:
        async for chunk in stream:
            yield chunk


class _ManagedEventSourceResponse(EventSourceResponse):
    """EventSourceResponse that releases pre-allocated slots if aborted before streaming starts."""

    def __init__(
        self,
        content: AsyncIterator[str],
        *,
        connection: SSEConnection,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(content=content, headers=headers)
        self._sse_connection = connection

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Starlette can cancel stream_response while suspended inside await send(...),
            # leaving body_iterator open; closing it explicitly runs async cleanup at once.
            with anyio.CancelScope(shield=True):
                try:
                    aclose = getattr(self.body_iterator, "aclose", None)
                    if callable(aclose):
                        with contextlib.suppress(Exception):
                            await aclose()
                finally:
                    if not self._sse_connection.is_closed():
                        await connection_manager.disconnect(
                            self._sse_connection.connection_id,
                            expected=self._sse_connection,
                        )


def _merge_sse_headers(extra_headers: Mapping[str, str] | None) -> dict[str, str]:
    merged: dict[str, str] = dict(DEFAULT_SSE_HEADERS)
    if not extra_headers:
        return merged
    lower_keys = {k.lower(): k for k in merged}
    for key, value in extra_headers.items():
        existing = lower_keys.get(key.lower())
        if existing is not None and existing != key:
            del merged[existing]
        merged[key] = value
        lower_keys[key.lower()] = key
    return merged


async def sse_response(
    request: Request,
    handler: ISSEHandler,
    connection_id: str | None = None,
    replay_scope: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> EventSourceResponse:
    """
    Validate SSE connection limits before sending headers and return an EventSourceResponse.

    Injects ``Cache-Control: no-cache`` and ``X-Accel-Buffering: no`` by default.
    Raises ``HTTPException`` (503 / 429) if connection caps are exceeded.
    """
    try:
        connection = await _connect_from_request(request, connection_id, replay_scope)
    except SSEConnectionLimitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    return _ManagedEventSourceResponse(
        _stream_connection(request, handler, connection),
        connection=connection,
        headers=_merge_sse_headers(headers),
    )


async def _consume_handler_events(
    handler: ISSEHandler,
    connection: SSEConnection,
) -> None:
    """
    Consume events from handler and send to connection

    :param handler: SSE handler
    :param connection: SSE connection
    """
    try:
        async for event in handler.generate_events(connection):
            if connection.is_closed():
                break
            await connection.send(event)
    except asyncio.CancelledError:
        # Task cancelled, exit gracefully
        pass
    except Exception as e:
        log.error(f"Handler event generation error: {e}")
