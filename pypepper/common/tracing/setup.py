"""Tracer provider setup, shutdown, and optional OpenTelemetry fallback."""

from __future__ import annotations

import atexit
import inspect
import threading
from contextlib import AbstractContextManager, nullcontext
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

    def set_attributes(self, attributes: Any) -> None:
        return None

    def set_status(self, status: Any, description: str | None = None) -> None:
        return None

    def record_exception(self, exception: BaseException, *args: Any, **kwargs: Any) -> None:
        return None

    def add_event(self, name: str, attributes: Any = None, timestamp: int | None = None) -> None:
        return None

    def add_link(self, context: Any, attributes: Any = None) -> None:
        return None

    def update_name(self, name: str) -> None:
        return None

    def is_recording(self) -> bool:
        return False

    def end(self, end_time: int | None = None) -> None:
        return None

    def __enter__(self) -> _NoOpSpan:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _NoOpTracer:
    """Lightweight no-op tracer used when OpenTelemetry is not installed."""

    def start_as_current_span(self, name: str, *args: Any, **kwargs: Any) -> AbstractContextManager[_NoOpSpan]:
        return nullcontext(_NOOP_SPAN)

    def start_span(self, name: str, *args: Any, **kwargs: Any) -> _NoOpSpan:
        return _NOOP_SPAN


_NOOP_SPAN = _NoOpSpan()
_NOOP_TRACER: TracerLike = _NoOpTracer()
_DEFAULT_FLUSH_TIMEOUT_MILLIS = 2000

_setup_lock = threading.RLock()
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


def _install_provider(provider: TracerProvider) -> None:
    """Install ``provider`` as the active global TracerProvider (caller holds _setup_lock)."""
    global _provider
    _allow_tracer_provider_override()
    _otel_trace.set_tracer_provider(provider)
    _provider = provider


def _force_flush_bounded(provider: Any) -> None:
    """Call ``provider.force_flush`` with a bounded timeout when supported."""
    force_flush = getattr(provider, "force_flush", None)
    if not callable(force_flush):
        return
    accepts_timeout = False
    try:
        params = inspect.signature(force_flush).parameters
        accepts_timeout = "timeout_millis" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        accepts_timeout = False
    if accepts_timeout:
        force_flush(timeout_millis=_DEFAULT_FLUSH_TIMEOUT_MILLIS)
    else:
        force_flush()


def shutdown() -> None:
    """Flush and shut down the PyPepper-configured TracerProvider, if any."""
    global _provider, _record_query
    with _setup_lock:
        _record_query = False
        if not _HAS_OTEL:
            _provider = None
            return
        if _provider is None:
            # Preserve any host-application TracerProvider when PyPepper did not install one.
            return
        provider = _provider
        _provider = None
        try:
            try:
                _force_flush_bounded(provider)
            finally:
                provider.shutdown()
        finally:
            _allow_tracer_provider_override()
            _otel_trace.set_tracer_provider(_otel_trace.NoOpTracerProvider())
            # Leave the OpenTelemetry set-once gate open so host apps can still register a provider.
            _otel_trace._TRACER_PROVIDER_SET_ONCE = Once()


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

    with _setup_lock:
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
        otlp_endpoint = (
            str(getattr(otlp_cfg, "endpoint", None) or "").strip() if otlp_cfg is not None else ""
        ) or "http://127.0.0.1:4318"
        batch_raw = getattr(otlp_cfg, "batch", None) if otlp_cfg is not None else None
        otlp_batch = True if batch_raw is None else bool(batch_raw)

        if not console and not otlp_enabled:
            return

        if not _HAS_OTEL:
            raise missing_extra_error("OpenTelemetry tracing", "tracing")

        resource = Resource.create({"service.name": service_name})
        provider = _TracerProvider(resource=resource)
        try:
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
        except BaseException:
            provider.shutdown()
            raise

        _record_query = bool(getattr(tracing_cfg, "recordQuery", False))
        _install_provider(provider)

        if not _atexit_registered:
            atexit.register(shutdown)
            _atexit_registered = True

        from pypepper.common.system import _prioritize_shutdown_atexit

        _prioritize_shutdown_atexit()


def setup_for_tests(exporter: Any, service_name: str = "pypepper-test") -> TracerProvider:
    """
    Install a TracerProvider that exports to the given span exporter (tests only).

    Uses SimpleSpanProcessor so spans are available immediately after the request.
    """
    with _setup_lock:
        if not _HAS_OTEL:
            raise missing_extra_error("OpenTelemetry tracing", "tracing")
        shutdown()
        resource = Resource.create({"service.name": service_name})
        provider = _TracerProvider(resource=resource)
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        _install_provider(provider)
        return provider
