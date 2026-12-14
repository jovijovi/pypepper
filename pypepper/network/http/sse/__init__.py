"""SSE (Server-Sent Events) module for PyPepper."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypepper.common._optional import LazyExport, make_lazy_getattr

if TYPE_CHECKING:
    from pypepper.network.http.sse.event import SSEEvent
    from pypepper.network.http.sse.security import require_sse_api_key, verify_sse_api_key
    from pypepper.network.http.sse.stream import sse_response, sse_stream

__getattr__ = make_lazy_getattr(
    __name__,
    {
        "SSEEvent": LazyExport("pypepper.network.http.sse.event", "http", attr="SSEEvent"),
        "require_sse_api_key": LazyExport(
            "pypepper.network.http.sse.security",
            "http",
            attr="require_sse_api_key",
        ),
        "verify_sse_api_key": LazyExport(
            "pypepper.network.http.sse.security",
            "http",
            attr="verify_sse_api_key",
        ),
        "sse_response": LazyExport("pypepper.network.http.sse.stream", "http", attr="sse_response"),
        "sse_stream": LazyExport("pypepper.network.http.sse.stream", "http", attr="sse_stream"),
    },
)

__all__ = [
    "SSEEvent",
    "require_sse_api_key",
    "sse_response",
    "sse_stream",
    "verify_sse_api_key",
]
