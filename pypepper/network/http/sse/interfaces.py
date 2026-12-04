from __future__ import annotations

from abc import ABCMeta, abstractmethod
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from pypepper.common.context import Context

if TYPE_CHECKING:
    from fastapi.sse import ServerSentEvent


class ISSEEvent(metaclass=ABCMeta):
    """SSE Event interface"""

    event: str | None
    id: str | None

    @abstractmethod
    def to_server_sent_event(self) -> ServerSentEvent:
        """
        Convert to FastAPI ServerSentEvent
        :return: ServerSentEvent instance
        """
        pass


class ISSEConnection(metaclass=ABCMeta):
    """SSE Connection interface"""

    connection_id: str
    context: Context
    last_event_id: str | None
    replay_scope: str | None

    @abstractmethod
    async def send(self, event: ISSEEvent, *, record: bool = True) -> bool:
        """
        Send event to client
        :param event: SSE event
        :param record: Whether to record into the connection's replay_scope buffer
        :return: True if sent successfully
        """
        pass

    @abstractmethod
    async def ping(self) -> None:
        """Send heartbeat to keep connection alive"""
        pass

    @abstractmethod
    async def disconnect(self) -> None:
        """Disconnect and cleanup resources"""
        pass

    @abstractmethod
    def is_closed(self) -> bool:
        """
        Check if connection is closed
        :return: True if closed
        """
        pass

    @abstractmethod
    def get_stats(self) -> dict[str, Any]:
        """
        Get connection statistics
        :return: Statistics dict
        """
        pass


class ISSEConnectionManager(metaclass=ABCMeta):
    """SSE Connection Manager interface"""

    @abstractmethod
    async def connect(
        self,
        connection_id: str | None = None,
        last_event_id: str | None = None,
        client_ip: str | None = None,
        api_key: str | None = None,
        replay_scope: str | None = None,
    ) -> ISSEConnection:
        """
        Establish new SSE connection
        :param connection_id: Connection ID (auto-generate if None)
        :param last_event_id: Last received event ID (for reconnection)
        :param client_ip: Client IP address
        :param api_key: API key for authentication
        :param replay_scope: Optional isolated replay bucket name for Last-Event-ID
        :return: SSE connection instance
        """
        pass

    @abstractmethod
    async def disconnect(
        self,
        connection_id: str,
        *,
        expected: ISSEConnection | None = None,
    ) -> None:
        """
        Disconnect and remove connection
        :param connection_id: Connection ID
        :param expected: If given, remove only when the registered connection is this exact instance
        """
        pass

    @abstractmethod
    def get_connection(self, connection_id: str) -> ISSEConnection | None:
        """
        Get connection by ID
        :param connection_id: Connection ID
        :return: Connection instance or None
        """
        pass

    @abstractmethod
    def get_all_connections(self) -> list[ISSEConnection]:
        """
        Get all active connections
        :return: List of connections
        """
        pass

    @abstractmethod
    async def broadcast(
        self,
        event: ISSEEvent,
        *,
        replay_scope: str | None = None,
    ) -> int:
        """
        Broadcast event to active connections (all, or filtered to ``replay_scope``)
        :param event: SSE event
        :param replay_scope: Optional scope filter and replay bucket
        :return: Number of connections that received the event
        """
        pass


class ISSEHandler(metaclass=ABCMeta):
    """SSE Handler interface"""

    @abstractmethod
    async def on_connect(self, connection: ISSEConnection) -> None:
        """
        Called when client connects
        :param connection: SSE connection
        """
        pass

    @abstractmethod
    async def on_disconnect(self, connection: ISSEConnection) -> None:
        """
        Called when client disconnects
        :param connection: SSE connection
        """
        pass

    @abstractmethod
    def generate_events(
        self,
        connection: ISSEConnection,
    ) -> AsyncIterator[ISSEEvent]:
        """
        Generate events for the connection (async generator)
        :param connection: SSE connection
        :return: Async iterator of SSE events
        """
        ...
