"""OpenTelemetry tracing setup and lazy HTTP middleware exports."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypepper.common._optional import LazyExport, make_lazy_getattr
from pypepper.common.tracing.setup import (
    TracerLike,
    get_tracer,
    is_tracing_available,
    setup_for_tests,
    setup_from_config,
    should_record_query,
    shutdown,
)

if TYPE_CHECKING:
    from pypepper.common.tracing.middleware import TracingMiddleware

__getattr__ = make_lazy_getattr(
    __name__,
    {
        "TracingMiddleware": LazyExport(
            "pypepper.common.tracing.middleware",
            "http,tracing",
            attr="TracingMiddleware",
        ),
    },
)

__all__ = [
    "TracerLike",
    "TracingMiddleware",
    "get_tracer",
    "is_tracing_available",
    "setup_for_tests",
    "setup_from_config",
    "should_record_query",
    "shutdown",
]
