"""SSE connection registry and limits."""

from __future__ import annotations

import asyncio
import contextlib
from collections import OrderedDict, deque
from collections.abc import MutableMapping
from http import HTTPStatus
from threading import Lock
from typing import Any, Final, TypeVar, cast

from pypepper.common.config import config
from pypepper.common.context import Context
from pypepper.common.log import log
from pypepper.common.utils import uuid
from pypepper.exceptions import InternalException
from pypepper.network.http.sse.interfaces import (
    ISSEConnection,
    ISSEConnectionManager,
    ISSEEvent,
)

T = TypeVar("T")

# Sentinel queued on disconnect to wake a blocked sse_stream consumer promptly.
_CLOSE_SENTINEL: Final[object] = object()


class SSEConnectionLimitError(InternalException):
    """Raised when global or per-IP SSE connection limits are exceeded."""

    status_code: HTTPStatus

    def __init__(self, message: str, *, status_code: HTTPStatus) -> None:
        super().__init__(message)
        self.status_code = status_code


def _sse_config_value(name: str, default: T) -> T:
    try:
        yml = config.get_yml_config()
        if yml is None:
            return default
        sse = yml.sse
        value = getattr(sse, name, None)
        return default if value is None else cast(T, value)
    except Exception:
        return default


class SSEConnection(ISSEConnection):
    """SSE Connection implementation"""

    DEFAULT_MAX_QUEUE_SIZE = 500

    def __init__(
        self,
        connection_id: str,
        queue: asyncio.Queue[Any],
        context: Context | None = None,
        last_event_id: str | None = None,
        replay_scope: str | None = None,
    ) -> None:
        self.connection_id = connection_id
        self.context = context or Context(context_id=connection_id)
        self.last_event_id = last_event_id
        self.replay_scope = replay_scope
        self._queue: asyncio.Queue[Any] = queue
        self._closed = False
        self._dropped_events = 0

    def _enqueue_close_sentinel(self) -> None:
        """Push a wake-up sentinel so an awaiting stream exits without waiting for timeout."""
        try:
            self._queue.put_nowait(_CLOSE_SENTINEL)
        except asyncio.QueueFull:
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                self._queue.put_nowait(_CLOSE_SENTINEL)

    @classmethod
    def max_queue_size(cls) -> int:
        return int(_sse_config_value("maxQueueSize", cls.DEFAULT_MAX_QUEUE_SIZE))

    async def send(self, event: ISSEEvent, *, record: bool = True) -> bool:
        """
        Send event to client

        :param event: SSE event
        :param record: When True and ``replay_scope`` is set, events with an ``id``
            are stored in that scope's Last-Event-ID replay buffer
        :return: True if sent successfully, False if dropped
        """
        if self._closed:
            return False

        try:
            # Non-blocking mode: drop event if queue is full
            self._queue.put_nowait(event)
            if record and event.id and self.replay_scope:
                connection_manager.record_event(event, scope=self.replay_scope)
            log.request_id(self.connection_id).debug(f"SSE event sent: event={event.event}, id={event.id}")
            return True

        except asyncio.QueueFull:
            self._dropped_events += 1
            log.request_id(self.connection_id).warn(
                f"SSE event dropped (queue full): event={event.event}, total_dropped={self._dropped_events}"
            )
            return False

    async def ping(self) -> None:
        """Send heartbeat to keep connection alive"""
        from pypepper.network.http.sse.event import SSEEvent

        await self.send(SSEEvent.ping(), record=False)

    async def receive(self, timeout: float) -> ISSEEvent | None:
        """Wait up to ``timeout`` seconds for the next event, or ``None`` if closed."""
        item = await asyncio.wait_for(self._queue.get(), timeout=timeout)
        if item is _CLOSE_SENTINEL:
            return None
        return cast(ISSEEvent, item)

    async def disconnect(self) -> None:
        """Disconnect and cleanup resources"""
        if self._closed:
            return
        self._closed = True
        self._enqueue_close_sentinel()
        log.request_id(self.connection_id).info(f"SSE connection closed: {self.connection_id}")

    def is_closed(self) -> bool:
        """
        Check if connection is closed
        :return: True if closed
        """
        return self._closed

    def get_stats(self) -> dict[str, Any]:
        """
        Get connection statistics
        :return: Statistics dict
        """
        return {
            "connection_id": self.connection_id,
            "queue_size": self._queue.qsize(),
            "dropped_events": self._dropped_events,
            "is_closed": self._closed,
            "last_event_id": self.last_event_id,
        }


class SSEConnectionManager(ISSEConnectionManager):
    """SSE Connection Manager (explicit singleton)"""

    DEFAULT_MAX_CONNECTIONS = 100
    DEFAULT_MAX_CONNECTIONS_PER_IP = 5
    EVENT_LOG_MAX = 128
    EVENT_SCOPE_MAX = 256

    _instance: SSEConnectionManager | None = None
    _init_lock = Lock()
    _lock: Lock
    _connections: MutableMapping[str, SSEConnection]
    _event_logs: OrderedDict[str, deque[ISSEEvent]]

    def __new__(cls) -> SSEConnectionManager:
        with cls._init_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._lock = Lock()
                inst._connections = {}
                inst._event_logs = OrderedDict()
                cls._instance = inst
            return cls._instance

    def __init__(self) -> None:
        pass

    def _record_event_locked(self, event: ISSEEvent, *, scope: str) -> None:
        if not event.id or not scope:
            return
        bucket = self._event_logs.get(scope)
        if bucket is None:
            while len(self._event_logs) >= self.EVENT_SCOPE_MAX:
                self._event_logs.popitem(last=False)
            bucket = deque(maxlen=self.EVENT_LOG_MAX)
            self._event_logs[scope] = bucket
        else:
            self._event_logs.move_to_end(scope)
        bucket.append(event)

    def _events_after_locked(self, last_event_id: str, *, scope: str) -> list[ISSEEvent]:
        if not last_event_id or not scope:
            return []
        bucket = self._event_logs.get(scope)
        if bucket is None:
            return []
        out: list[ISSEEvent] = []
        seen = False
        for event in bucket:
            if seen:
                out.append(event)
            elif event.id == last_event_id:
                seen = True
        return out if seen else []

    def record_event(self, event: ISSEEvent, *, scope: str) -> None:
        """Remember an event with an id inside the isolated ``scope`` replay ring."""
        if not event.id or not scope:
            return
        with self._lock:
            self._record_event_locked(event, scope=scope)

    def events_after(self, last_event_id: str, *, scope: str) -> list[ISSEEvent]:
        """Events strictly after ``last_event_id`` in ``scope``, or empty if absent."""
        if not last_event_id or not scope:
            return []
        with self._lock:
            return self._events_after_locked(last_event_id, scope=scope)

    def clear_replay_log(self, scope: str | None = None) -> None:
        """Clear replay events for a single ``scope``, or all scopes when ``None``."""
        with self._lock:
            if scope is None:
                self._event_logs.clear()
            else:
                self._event_logs.pop(scope, None)

    @property
    def MAX_CONNECTIONS(self) -> int:
        return self._effective_max_connections()

    @MAX_CONNECTIONS.setter
    def MAX_CONNECTIONS(self, value: int) -> None:
        # Allow tests to override via instance attribute
        object.__setattr__(self, "_max_connections_override", value)

    @property
    def MAX_CONNECTIONS_PER_IP(self) -> int:
        override = getattr(self, "_max_connections_per_ip_override", None)
        if override is not None:
            return int(override)
        return int(_sse_config_value("maxConnectionsPerIP", self.DEFAULT_MAX_CONNECTIONS_PER_IP))

    @MAX_CONNECTIONS_PER_IP.setter
    def MAX_CONNECTIONS_PER_IP(self, value: int) -> None:
        object.__setattr__(self, "_max_connections_per_ip_override", value)

    def _effective_max_connections(self) -> int:
        override = getattr(self, "_max_connections_override", None)
        if override is not None:
            return int(override)
        return int(_sse_config_value("maxTotalConnections", self.DEFAULT_MAX_CONNECTIONS))

    async def connect(
        self,
        connection_id: str | None = None,
        last_event_id: str | None = None,
        client_ip: str | None = None,
        api_key: str | None = None,
        replay_scope: str | None = None,
    ) -> SSEConnection:
        """
        Establish new SSE connection

        :param connection_id: Connection ID (auto-generate if None)
        :param last_event_id: Last received event ID (for reconnection)
        :param client_ip: Client IP address
        :param api_key: API key for authentication
        :param replay_scope: Isolated replay bucket for Last-Event-ID (default None = no replay)
        :return: SSE connection instance
        :raises SSEConnectionLimitError: If total or per-IP connection limit is reached
        """
        if not connection_id:
            connection_id = uuid.new_uuid()

        queue: asyncio.Queue[ISSEEvent | object] = asyncio.Queue(maxsize=SSEConnection.max_queue_size())

        context = Context(context_id=connection_id)
        context.with_value("client_ip", client_ip)
        context.with_value("api_key", api_key)
        context.with_value("last_event_id", last_event_id)
        context.with_value("replay_scope", replay_scope)

        connection = SSEConnection(
            connection_id=connection_id,
            queue=queue,
            context=context,
            last_event_id=last_event_id,
            replay_scope=replay_scope,
        )

        # Replay lookup and connection registration share the same critical section
        # with broadcast() so reconnects never duplicate or lose concurrent broadcasts.
        with self._lock:
            old = self._connections.get(connection_id)
            effective_count = len(self._connections) - (1 if old is not None else 0)
            max_connections = self._effective_max_connections()
            if effective_count >= max_connections:
                raise SSEConnectionLimitError(
                    f"Maximum connections reached: {max_connections}",
                    status_code=HTTPStatus.SERVICE_UNAVAILABLE,
                )

            if client_ip:
                ip_count = sum(
                    1
                    for cid, conn in self._connections.items()
                    if cid != connection_id and conn.context.context.get("client_ip") == client_ip
                )
                if ip_count >= self.MAX_CONNECTIONS_PER_IP:
                    raise SSEConnectionLimitError(
                        f"Maximum connections per IP reached: {self.MAX_CONNECTIONS_PER_IP}",
                        status_code=HTTPStatus.TOO_MANY_REQUESTS,
                    )

            # Replace duplicate id by closing old entry first
            if old is not None:
                old._closed = True
                old._enqueue_close_sentinel()

            if last_event_id and replay_scope:
                for event in self._events_after_locked(last_event_id, scope=replay_scope):
                    try:
                        connection._queue.put_nowait(event)
                    except asyncio.QueueFull:
                        break

            self._connections[connection_id] = connection
            total = len(self._connections)

        log.request_id(connection_id).info(
            f"SSE connection established: {connection_id}, "
            f"last_event_id={last_event_id}, "
            f"replay_scope={replay_scope}, "
            f"client_ip={client_ip}, "
            f"total_connections={total}"
        )

        return connection

    async def disconnect(
        self,
        connection_id: str,
        *,
        expected: ISSEConnection | None = None,
    ) -> None:
        """
        Disconnect and remove connection

        :param connection_id: Connection ID
        :param expected: When provided, only remove from the registry if the currently
            registered connection is this exact instance (prevents a replaced stream's
            teardown from evicting its replacement).
        """
        with self._lock:
            current = self._connections.get(connection_id)
            if current is None or (expected is not None and current is not expected):
                removed = None
            else:
                removed = self._connections.pop(connection_id, None)
            remaining = len(self._connections)

        if removed is not None:
            await removed.disconnect()
            log.request_id(connection_id).info(
                f"SSE connection removed: {connection_id}, remaining_connections={remaining}"
            )
        elif expected is not None and not expected.is_closed():
            await expected.disconnect()

    async def disconnect_all(self) -> int:
        """Disconnect and clear all active SSE connections (for server shutdown)."""
        with self._lock:
            connections = list(self._connections.values())
            self._connections.clear()
        for conn in connections:
            with contextlib.suppress(Exception):
                await conn.disconnect()
        if connections:
            log.info(f"Disconnected all active SSE connections: count={len(connections)}")
        return len(connections)

    def get_connection(self, connection_id: str) -> SSEConnection | None:
        """
        Get connection by ID

        :param connection_id: Connection ID
        :return: Connection instance or None
        """
        with self._lock:
            return self._connections.get(connection_id)

    def get_all_connections(self) -> list[ISSEConnection]:
        """
        Get all active connections

        :return: List of connections
        """
        with self._lock:
            return list(self._connections.values())

    async def broadcast(
        self,
        event: ISSEEvent,
        *,
        replay_scope: str | None = None,
    ) -> int:
        """
        Broadcast event to active connections.

        When ``replay_scope`` is provided, delivers only to active connections
        matching that scope and records ``event`` (if it has an ``id``) in that
        scope's replay ring. When ``None``, delivers to all active connections
        without recording into any replay ring.
        """
        with self._lock:
            if event.id and replay_scope:
                self._record_event_locked(event, scope=replay_scope)
            active_connections: list[ISSEConnection] = [
                conn
                for conn in self._connections.values()
                if not conn.is_closed() and (replay_scope is None or conn.replay_scope == replay_scope)
            ]

        results = await asyncio.gather(
            *[conn.send(event, record=False) for conn in active_connections],
            return_exceptions=True,
        )

        success_count = sum(1 for result in results if result is True)

        log.info(
            f"SSE broadcast: event={event.event}, scope={replay_scope}, "
            f"connections={len(active_connections)}, success={success_count}"
        )

        return success_count

    def get_stats(self) -> dict[str, Any]:
        """
        Get global connection statistics

        :return: Statistics dict
        """
        connections = [c for c in self.get_all_connections() if isinstance(c, SSEConnection)]
        return {
            "total_connections": len(connections),
            "active_connections": len([c for c in connections if not c.is_closed()]),
            "connection_stats": [conn.get_stats() for conn in connections],
            "total_dropped_events": sum(conn._dropped_events for conn in connections),
        }

    def reset(self) -> None:
        """Reset connections, test overrides, and replay logs (tests / process reset)."""
        with self._lock:
            self._connections.clear()
            self.__dict__.pop("_max_connections_override", None)
            self.__dict__.pop("_max_connections_per_ip_override", None)
        self.clear_replay_log()


# Global connection manager instance
connection_manager = SSEConnectionManager()
