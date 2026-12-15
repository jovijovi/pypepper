"""OpenTelemetry tracing setup and lazy HTTP middleware exports."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypepper.common._optional import LazyExport, make_lazy_accessors
from pypepper.common.tracing.setup import (
    TracerLike,
    get_tracer,
    is_tracing_available,
    setup_for_tests,
    setup_from_config,
    should_record_query,
    shutdown,
)

_LAZY_EXPORTS = {
    "TracingMiddleware": LazyExport(
        "pypepper.common.tracing.middleware",
        "http,tracing",
        attr="TracingMiddleware",
    ),
}

if TYPE_CHECKING:
    from pypepper.common.tracing.middleware import TracingMiddleware
else:
    __getattr__, __dir__ = make_lazy_accessors(__name__, _LAZY_EXPORTS)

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
