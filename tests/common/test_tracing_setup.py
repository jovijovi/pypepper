from __future__ import annotations

from types import SimpleNamespace

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from pypepper.common.tracing import setup as tracing_setup
from pypepper.common.tracing import setup_for_tests, setup_from_config, should_record_query, shutdown


def test_setup_from_config_missing_section_disables():
    setup_from_config(SimpleNamespace())
    assert isinstance(trace.get_tracer_provider(), (trace.NoOpTracerProvider, trace.ProxyTracerProvider))
    shutdown()


def test_setup_from_config_enabled_false():
    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=False,
                serviceName="x",
                console=True,
                otlp=SimpleNamespace(enabled=False, endpoint="http://127.0.0.1:4318"),
            )
        )
    )
    assert isinstance(trace.get_tracer_provider(), (trace.NoOpTracerProvider, trace.ProxyTracerProvider))
    shutdown()


def test_disabled_setup_and_shutdown_preserve_host_tracer_provider():
    host_provider = TracerProvider()
    tracing_setup._allow_tracer_provider_override()
    trace.set_tracer_provider(host_provider)
    try:
        setup_from_config(SimpleNamespace())
        assert trace.get_tracer_provider() is host_provider

        setup_from_config(
            SimpleNamespace(
                tracing=SimpleNamespace(
                    enabled=False,
                    serviceName="host-preserve",
                    console=True,
                    otlp=SimpleNamespace(enabled=False),
                )
            )
        )
        assert trace.get_tracer_provider() is host_provider

        shutdown()
        assert trace.get_tracer_provider() is host_provider
    finally:
        host_provider.shutdown()
        tracing_setup._allow_tracer_provider_override()
        trace.set_tracer_provider(trace.NoOpTracerProvider())


def test_setup_enabled_then_disabled_shuts_down_pypepper_provider():
    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="toggle-off",
                console=True,
                otlp=SimpleNamespace(enabled=False),
            )
        )
    )
    assert isinstance(trace.get_tracer_provider(), TracerProvider)

    setup_from_config(SimpleNamespace(tracing=SimpleNamespace(enabled=False)))
    assert isinstance(trace.get_tracer_provider(), trace.NoOpTracerProvider)


def test_shutdown_resets_state_even_when_force_flush_raises():
    class _FailingFlushProvider:
        def __init__(self) -> None:
            self.shutdown_called = False

        def force_flush(self) -> None:
            raise RuntimeError("flush-boom")

        def shutdown(self) -> None:
            self.shutdown_called = True

    fake_provider = _FailingFlushProvider()
    tracing_setup._provider = fake_provider  # type: ignore[assignment]
    tracing_setup._record_query = True

    with pytest.raises(RuntimeError, match="flush-boom"):
        shutdown()

    assert fake_provider.shutdown_called is True
    assert tracing_setup._provider is None
    assert should_record_query() is False


def test_setup_otlp_init_failure_cleans_up_partial_provider(monkeypatch):
    shutdown_calls: list[TracerProvider] = []
    orig_shutdown = TracerProvider.shutdown

    def _spy_shutdown(self) -> None:
        shutdown_calls.append(self)
        orig_shutdown(self)

    monkeypatch.setattr(TracerProvider, "shutdown", _spy_shutdown)
    monkeypatch.setattr(
        tracing_setup, "load_optional_module", lambda *args, **kwargs: (_ for _ in ()).throw(ImportError("no-otlp"))
    )

    with pytest.raises(ImportError, match="no-otlp"):
        setup_from_config(
            SimpleNamespace(
                tracing=SimpleNamespace(
                    enabled=True,
                    serviceName="partial-fail",
                    console=True,
                    recordQuery=True,
                    otlp=SimpleNamespace(enabled=True, endpoint="http://127.0.0.1:4318"),
                )
            )
        )

    assert len(shutdown_calls) == 1
    assert tracing_setup._provider is None
    assert should_record_query() is False


def test_setup_and_shutdown_are_thread_safe():
    import threading

    cfg = SimpleNamespace(
        tracing=SimpleNamespace(
            enabled=True,
            serviceName="concurrent-tracing",
            console=True,
            otlp=SimpleNamespace(enabled=False),
        )
    )
    errors: list[BaseException] = []

    def _worker() -> None:
        try:
            for _ in range(5):
                setup_from_config(cfg)
                shutdown()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert errors == []
    assert tracing_setup._provider is None


def test_noop_tracer_and_span_complete_interface():
    tracer = tracing_setup._NoOpTracer()
    direct_span = tracer.start_span("direct", kind="internal")
    with direct_span as sp:
        assert sp.is_recording() is False
        sp.set_attribute("k", "v")
        sp.set_attributes({"a": 1, "b": 2})
        sp.add_event("evt", {"n": 1}, timestamp=123)
        sp.add_link(object(), {"l": True})
        sp.update_name("renamed")
        sp.set_status("ok", "detail")
        sp.record_exception(RuntimeError("x"), {"attr": "val"}, escaped=False)
        sp.end()

    with tracer.start_as_current_span("ctx") as ctx_span:
        assert ctx_span.is_recording() is False
        ctx_span.record_exception(ValueError("y"), {"k": 1})


def test_setup_for_tests_exports_spans():
    exporter = InMemorySpanExporter()
    setup_for_tests(exporter, service_name="console-test")
    tracer = trace.get_tracer("t")
    with tracer.start_as_current_span("console-span"):
        pass
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].name == "console-span"
    shutdown()


def test_setup_otlp_configures_provider_without_network():
    """OTLP exporter is constructed; do not emit spans (would retry against :4318)."""
    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="otlp-test",
                console=False,
                otlp=SimpleNamespace(enabled=True, endpoint="http://127.0.0.1:4318"),
            ),
            serviceInfo=SimpleNamespace(serviceName="fallback"),
        )
    )
    provider = trace.get_tracer_provider()
    assert provider.__class__.__name__ == "TracerProvider"
    shutdown()


def test_setup_enabled_without_exporters_is_noop():
    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="noop",
                console=False,
                recordQuery=True,
                otlp=SimpleNamespace(enabled=False, endpoint="http://127.0.0.1:4318"),
            )
        )
    )
    assert isinstance(trace.get_tracer_provider(), (trace.NoOpTracerProvider, trace.ProxyTracerProvider))
    assert should_record_query() is False
    shutdown()


def test_setup_service_name_fallback_and_default():
    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName=None,
                console=True,
                otlp=SimpleNamespace(enabled=False, endpoint="http://127.0.0.1:4318"),
            ),
            serviceInfo=SimpleNamespace(serviceName="from-service-info"),
        )
    )
    assert trace.get_tracer_provider().__class__.__name__ == "TracerProvider"
    shutdown()

    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName=None,
                console=True,
                otlp=SimpleNamespace(enabled=False, endpoint="http://127.0.0.1:4318"),
            )
        )
    )
    assert trace.get_tracer_provider().__class__.__name__ == "TracerProvider"
    shutdown()


def test_setup_tracing_cfg_none():
    setup_from_config(SimpleNamespace(tracing=None))
    assert isinstance(trace.get_tracer_provider(), (trace.NoOpTracerProvider, trace.ProxyTracerProvider))
    shutdown()


def test_setup_otlp_defaults_to_batch_processor_and_supports_simple_override():
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="otlp-batch",
                console=False,
                recordQuery=True,
                otlp=SimpleNamespace(enabled=True, endpoint="http://127.0.0.1:4318"),
            )
        )
    )
    provider = trace.get_tracer_provider()
    processors = provider._active_span_processor._span_processors  # type: ignore[attr-defined]
    assert any(isinstance(p, BatchSpanProcessor) for p in processors)
    assert should_record_query() is True
    shutdown()
    assert should_record_query() is False

    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="otlp-simple",
                console=False,
                otlp=SimpleNamespace(enabled=True, endpoint="http://127.0.0.1:4318", batch=False),
            )
        )
    )
    provider = trace.get_tracer_provider()
    processors = provider._active_span_processor._span_processors  # type: ignore[attr-defined]
    assert any(isinstance(p, SimpleSpanProcessor) for p in processors)
    assert not any(isinstance(p, BatchSpanProcessor) for p in processors)
    shutdown()


def test_shutdown_allows_host_to_register_provider_afterwards():
    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="pypepper-tmp",
                console=True,
                otlp=SimpleNamespace(enabled=False),
            )
        )
    )
    shutdown()
    assert isinstance(trace.get_tracer_provider(), trace.NoOpTracerProvider)

    host_provider = TracerProvider()
    trace.set_tracer_provider(host_provider)
    try:
        assert trace.get_tracer_provider() is host_provider
    finally:
        host_provider.shutdown()
        tracing_setup._allow_tracer_provider_override()
        trace.set_tracer_provider(trace.NoOpTracerProvider())


def test_shutdown_passes_bounded_timeout_when_supported_and_whitespace_otlp_endpoint():
    flush_calls: list[dict[str, object]] = []

    class _TimeoutAwareProvider:
        def force_flush(self, timeout_millis: int = 30000) -> bool:
            flush_calls.append({"timeout_millis": timeout_millis})
            return True

        def shutdown(self) -> None:
            pass

    tracing_setup._provider = _TimeoutAwareProvider()  # type: ignore[assignment]
    shutdown()
    assert flush_calls == [{"timeout_millis": tracing_setup._DEFAULT_FLUSH_TIMEOUT_MILLIS}]

    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="ws-otlp",
                console=False,
                otlp=SimpleNamespace(enabled=True, endpoint="   "),
            )
        )
    )
    assert isinstance(trace.get_tracer_provider(), TracerProvider)
    shutdown()


def test_shutdown_handles_missing_and_uninspectable_force_flush(monkeypatch):
    import inspect

    class _NoFlushProvider:
        def __init__(self) -> None:
            self.shut_down = False

        def shutdown(self) -> None:
            self.shut_down = True

    no_flush = _NoFlushProvider()
    try:
        tracing_setup._provider = no_flush  # type: ignore[assignment]
        shutdown()
        assert no_flush.shut_down is True

        calls: list[str] = []

        class _PlainFlushProvider:
            def force_flush(self) -> None:
                calls.append("plain-flushed")

            def shutdown(self) -> None:
                calls.append("shut-down")

        monkeypatch.setattr(inspect, "signature", lambda _fn: (_ for _ in ()).throw(ValueError("no sig")))
        tracing_setup._provider = _PlainFlushProvider()  # type: ignore[assignment]
        shutdown()
        assert calls == ["plain-flushed", "shut-down"]
    finally:
        shutdown()


def test_setup_otlp_preserves_existing_v1_traces_suffix(monkeypatch):
    captured: list[str] = []

    class _FakeExporter:
        def __init__(self, *, endpoint: str) -> None:
            captured.append(endpoint)

        def export(self, _spans):
            return None

        def shutdown(self) -> None:
            pass

    monkeypatch.setattr(tracing_setup, "load_optional_module", lambda *_a, **_k: _FakeExporter)
    setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="otlp-suffix",
                console=False,
                otlp=SimpleNamespace(enabled=True, endpoint="http://127.0.0.1:4318/v1/traces/"),
            )
        )
    )
    try:
        assert captured == ["http://127.0.0.1:4318/v1/traces"]
    finally:
        shutdown()
