"""SSE event payload helpers."""

from __future__ import annotations

import json
from typing import Any

from fastapi.sse import ServerSentEvent

from pypepper.network.http.sse.interfaces import ISSEEvent


def validate_sse_single_line(field_name: str, value: str) -> None:
    """Reject CR/LF in single-line SSE header fields to prevent frame injection."""
    if "\n" in value or "\r" in value:
        raise ValueError(f"SSE field {field_name!r} must not contain CR or LF characters")


def validate_sse_id(value: str) -> None:
    """Reject CR/LF and NUL in SSE ``id`` fields per the HTML SSE specification."""
    validate_sse_single_line("id", value)
    if "\x00" in value:
        raise ValueError("SSE field 'id' must not contain NUL characters")


def validate_sse_retry(value: Any) -> None:
    """Validate optional SSE ``retry`` field as a non-negative integer."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("SSE field 'retry' must be a non-negative int")


class SSEEvent(ISSEEvent):
    """
    SSE Event wrapper
    Independent event definition for FastAPI ServerSentEvent
    """

    def __init__(
        self,
        data: Any = None,
        raw_data: str | None = None,
        event: str | None = None,
        id: str | None = None,
        retry: int | None = None,
        comment: str | None = None,
    ) -> None:
        """
        Initialize SSE event

        :param data: JSON-serializable data (mutually exclusive with raw_data)
        :param raw_data: Raw string data (mutually exclusive with data)
        :param event: Event type name
        :param id: Event ID (for reconnection)
        :param retry: Reconnection interval in milliseconds
        :param comment: Comment line (for keep-alive heartbeat)
        """
        if event is not None:
            validate_sse_single_line("event", event)
        if id is not None:
            validate_sse_id(id)
        if comment is not None:
            validate_sse_single_line("comment", comment)
        if data is not None and raw_data is not None:
            raise ValueError("Cannot set both 'data' and 'raw_data' on the same SSEEvent")
        if raw_data is not None and not isinstance(raw_data, str):
            raise TypeError("SSE field 'raw_data' must be a str")
        if retry is not None:
            validate_sse_retry(retry)
        if data is not None:
            # Fail eagerly at event construction instead of breaking mid-stream during broadcast.
            json.dumps(data, ensure_ascii=False)

        self.data = data
        self.raw_data = raw_data
        self.event = event
        self.id = id
        self.retry = retry
        self.comment = comment

    def to_server_sent_event(self) -> ServerSentEvent:
        """
        Convert to FastAPI ServerSentEvent
        :return: ServerSentEvent instance
        """
        return ServerSentEvent(
            data=self.data,
            raw_data=self.raw_data,
            event=self.event,
            id=self.id,
            retry=self.retry,
            comment=self.comment,
        )

    @staticmethod
    def ping(comment: str = "heartbeat") -> SSEEvent:
        """
        Create heartbeat event
        :param comment: Comment text
        :return: SSEEvent instance
        """
        return SSEEvent(comment=comment)

    @staticmethod
    def reconnect(retry_ms: int = 3000) -> SSEEvent:
        """
        Create reconnection configuration event
        :param retry_ms: Retry interval in milliseconds
        :return: SSEEvent instance
        """
        return SSEEvent(retry=retry_ms)


def new_sse_event(
    data: Any = None,
    event: str | None = None,
    id: str | None = None,
) -> SSEEvent:
    """
    Create SSE event

    :param data: Event data
    :param event: Event type
    :param id: Event ID
    :return: SSEEvent instance
    """
    return SSEEvent(data=data, event=event, id=id)
