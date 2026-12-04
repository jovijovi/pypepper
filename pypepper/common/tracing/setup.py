"""Tracer provider setup, shutdown, and optional OpenTelemetry fallback."""

from __future__ import annotations

import atexit
import contextlib
from collections.abc import Iterator
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, Protocol

from pypepper.common._optional import load_optional_module, missing_extra_error

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import TracerProvider

try:
    from opentelemetry import trace as _otel_trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider as _TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor
    from opentelemetry.util._once import Once

    _HAS_OTEL = True
except ModuleNotFoundError:
    _otel_trace = None  # type: ignore[assignment]
    Resource = None  # type: ignore[assignment,misc]
    _TracerProvider = None  # type: ignore[assignment,misc]
    BatchSpanProcessor = None  # type: ignore[assignment,misc]
    ConsoleSpanExporter = None  # type: ignore[assignment,misc]
    SimpleSpanProcessor = None  # type: ignore[assignment,misc]
    Once = None  # type: ignore[assignment,misc]
    _HAS_OTEL = False


class TracerLike(Protocol):
    """Minimal tracer interface satisfied by OpenTelemetry tracers and the NoOp fallback."""

    def start_as_current_span(self, name: str, *args: Any, **kwargs: Any) -> AbstractContextManager[Any]: ...


class _NoOpSpan:
    """Lightweight no-op span used when OpenTelemetry is not installed."""

    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def set_status(self, status: Any, description: str | None = None) -> None:
        return None

    def record_exception(self, exception: BaseException, **kwargs: Any) -> None:
        return None


class _NoOpTracer:
    """Lightweight no-op tracer used when OpenTelemetry is not installed."""

    @contextlib.contextmanager
    def start_as_current_span(self, name: str, *args: Any, **kwargs: Any) -> Iterator[_NoOpSpan]:
        yield _NoOpSpan()


_NOOP_TRACER: TracerLike = _NoOpTracer()

_provider: TracerProvider | None = None
_atexit_registered = False
_record_query = False


def is_tracing_available() -> bool:
    """Return True when the optional OpenTelemetry packages are installed."""
    return _HAS_OTEL


def get_tracer(name: str = "pypepper") -> TracerLike:
    """Return a tracer from the global provider (no-op when tracing is disabled or uninstalled)."""
    if not _HAS_OTEL:
        return _NOOP_TRACER
    return _otel_trace.get_tracer(name)


def should_record_query() -> bool:
    """Return whether TracingMiddleware should record ``url.query`` (default False)."""
    return _record_query


def _allow_tracer_provider_override() -> None:
    """Reset the global once-flag so tests / reload can replace the provider."""
    _otel_trace._TRACER_PROVIDER_SET_ONCE = Once()
    _otel_trace._TRACER_PROVIDER = None


def shutdown() -> None:
    """Flush and shut down the configured TracerProvider, if any."""
    global _provider, _record_query
    if not _HAS_OTEL:
        _provider = None
        _record_query = False
        return
    if _provider is not None:
        _provider.force_flush()
        _provider.shutdown()
        _provider = None
    _record_query = False
    _allow_tracer_provider_override()
    _otel_trace.set_tracer_provider(_otel_trace.NoOpTracerProvider())


def setup_from_config(yml_config: Any | None = None) -> None:
    """
    Configure OpenTelemetry from YAML config.

    Expected shape (all optional; missing section disables tracing)::

        tracing:
          enabled: false
          serviceName: pypepper
          console: false
          recordQuery: false
          otlp:
            enabled: false
            endpoint: http://127.0.0.1:4318
            batch: true
    """
    global _provider, _atexit_registered, _record_query

    shutdown()

    if yml_config is None or not hasattr(yml_config, "tracing"):
        return

    tracing_cfg = yml_config.tracing
    if tracing_cfg is None:
        return

    enabled = bool(getattr(tracing_cfg, "enabled", False))
    if not enabled:
        return

    service_name = getattr(tracing_cfg, "serviceName", None)
    if not service_name and hasattr(yml_config, "serviceInfo"):
        service_name = getattr(yml_config.serviceInfo, "serviceName", None)
    if not service_name:
        service_name = "pypepper"

    console = bool(getattr(tracing_cfg, "console", False))
    otlp_cfg = getattr(tracing_cfg, "otlp", None)
    otlp_enabled = bool(getattr(otlp_cfg, "enabled", False)) if otlp_cfg is not None else False
    otlp_endpoint = (getattr(otlp_cfg, "endpoint", None) if otlp_cfg is not None else None) or "http://127.0.0.1:4318"
    batch_raw = getattr(otlp_cfg, "batch", None) if otlp_cfg is not None else None
    otlp_batch = True if batch_raw is None else bool(batch_raw)

    if not console and not otlp_enabled:
        return

    if not _HAS_OTEL:
        raise missing_extra_error("OpenTelemetry tracing", "tracing")

    _record_query = bool(getattr(tracing_cfg, "recordQuery", False))

    resource = Resource.create({"service.name": service_name})
    provider = _TracerProvider(resource=resource)

    if console:
        # Simple processor so spans appear promptly in the terminal during local demos.
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    if otlp_enabled:
        otlp_exporter_cls = load_optional_module(
            "opentelemetry.exporter.otlp.proto.http.trace_exporter",
            "tracing",
            feature="OpenTelemetry OTLP export",
            attr="OTLPSpanExporter",
        )

        endpoint = str(otlp_endpoint).rstrip("/")
        if not endpoint.endswith("/v1/traces"):
            endpoint = f"{endpoint}/v1/traces"
        exporter = otlp_exporter_cls(endpoint=endpoint)
        if otlp_batch:
            provider.add_span_processor(BatchSpanProcessor(exporter))
        else:
            provider.add_span_processor(SimpleSpanProcessor(exporter))

    _allow_tracer_provider_override()
    _otel_trace.set_tracer_provider(provider)
    _provider = provider

    if not _atexit_registered:
        atexit.register(shutdown)
        _atexit_registered = True


def setup_for_tests(exporter: Any, service_name: str = "pypepper-test") -> TracerProvider:
    """
    Install a TracerProvider that exports to the given span exporter (tests only).

    Uses SimpleSpanProcessor so spans are available immediately after the request.
    """
    global _provider
    if not _HAS_OTEL:
        raise missing_extra_error("OpenTelemetry tracing", "tracing")
    shutdown()
    resource = Resource.create({"service.name": service_name})
    provider = _TracerProvider(resource=resource)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    _allow_tracer_provider_override()
    _otel_trace.set_tracer_provider(provider)
    _provider = provider
    return provider
