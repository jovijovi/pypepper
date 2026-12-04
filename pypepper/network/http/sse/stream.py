"""SSE streaming response helpers."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterable

from fastapi import Request
from fastapi.sse import ServerSentEvent

from pypepper.common.config import config
from pypepper.common.log import log
from pypepper.network.http.sse.connection import SSEConnection, connection_manager
from pypepper.network.http.sse.event import SSEEvent, validate_sse_single_line
from pypepper.network.http.sse.interfaces import ISSEHandler


def _stream_timeout_seconds() -> float:
    try:
        value = config.get_yml_config().sse.streamTimeoutSeconds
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
        validate_sse_single_line("id", event.id)
        if event.id:
            lines.append(f"id: {event.id}")

    if event.retry is not None:
        lines.append(f"retry: {event.retry}")

    if event.raw_data is not None:
        # Raw data mode: send as-is (preserve empty string as an empty data line)
        if event.raw_data == "":
            lines.append("data: ")
        else:
            for line in event.raw_data.splitlines():
                lines.append(f"data: {line}")
    elif event.data is not None:
        # JSON mode: serialize data
        data_str = json.dumps(event.data, ensure_ascii=False)
        lines.append(f"data: {data_str}")

    # SSE spec: events are separated by double newline
    return "\n".join(lines) + "\n\n"


async def sse_stream(
    request: Request,
    handler: ISSEHandler,
    connection_id: str | None = None,
    replay_scope: str | None = None,
) -> AsyncIterable[str]:
    """
    SSE stream generator

    Yields SSE-formatted strings ready for transmission.

    :param request: FastAPI Request object
    :param handler: SSE handler
    :param connection_id: Connection ID (optional, auto-generate if None)
    :param replay_scope: Isolated Last-Event-ID replay bucket (None disables shared replay)
    :return: AsyncIterable of SSE-formatted strings
    """
    # Extract metadata from request
    last_event_id = request.headers.get("Last-Event-ID")
    client_host = request.client.host if request.client is not None else None
    client_ip = getattr(request.state, "client_ip", client_host)
    api_key = getattr(request.state, "api_key", None)

    # Establish connection
    connection = await connection_manager.connect(
        connection_id=connection_id,
        last_event_id=last_event_id,
        client_ip=client_ip,
        api_key=api_key,
        replay_scope=replay_scope,
    )

    event_gen_task: asyncio.Task[None] | None = None
    try:
        # Trigger on_connect callback
        await handler.on_connect(connection)

        # Create event generation task
        event_gen_task = asyncio.create_task(_consume_handler_events(handler, connection))

        # Stream events from queue
        while not connection.is_closed() and not await request.is_disconnected():
            try:
                # Wait for event with timeout (for heartbeat)
                item = await connection.receive(timeout=_stream_timeout_seconds())
                if item is None:
                    break

                # Convert to ServerSentEvent and serialize to SSE format
                sse_event = item.to_server_sent_event()
                yield _serialize_sse_event(sse_event)

            except TimeoutError:
                if connection.is_closed():
                    break
                # Timeout: send heartbeat
                sse_event = SSEEvent.ping().to_server_sent_event()
                yield _serialize_sse_event(sse_event)
                continue

            except Exception as e:
                log.error(f"SSE stream error: {e}")
                break

    finally:
        # Always cancel background event generator, including on GeneratorExit / aclose()
        if event_gen_task is not None and not event_gen_task.done():
            event_gen_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await event_gen_task

        try:
            # Trigger on_disconnect callback without risking connection slot leak
            await handler.on_disconnect(connection)
        except Exception as exc:
            log.error(f"SSE on_disconnect error: id={connection.connection_id}, error={exc}")
        finally:
            # Cleanup connection (pass expected instance so a replaced stream cannot evict its replacement)
            await connection_manager.disconnect(connection.connection_id, expected=connection)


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
