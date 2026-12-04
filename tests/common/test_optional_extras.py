"""Unit tests for optional-extra lazy loaders and NoOp tracing fallback."""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from pypepper.common import _optional
from pypepper.common.tracing import setup as tracing_setup


def test_load_optional_module_success_and_missing(monkeypatch):
    mod = _optional.load_optional_module("json", "all")
    assert hasattr(mod, "dumps")
    dumps_fn = _optional.load_optional_module("json", "all", attr="dumps")
    assert dumps_fn({"a": 1}) == '{"a": 1}'

    def _boom(_name: str):
        raise ModuleNotFoundError("No module named 'missing_dep'", name="missing_dep")

    monkeypatch.setattr(importlib, "import_module", _boom)
    with pytest.raises(ImportError, match=r"optional 'sql' extra: pip install 'pypepper\[sql\]'"):
        _optional.load_optional_module("pypepper.helper.db.postgres", "sql", feature="postgres")

    err = _optional.missing_extra_error("TracingMiddleware", "http,tracing")
    assert "optional 'http,tracing' extras: pip install 'pypepper[http,tracing]'" in str(err)


def test_lazy_packages_raise_attribute_error_and_actionable_import_error(monkeypatch):
    import pypepper.common.tracing as tracing_pkg
    import pypepper.helper as helper_pkg
    import pypepper.helper.db as db_pkg
    import pypepper.network as net_pkg
    import pypepper.network.http as http_pkg
    import pypepper.network.http.sse as sse_pkg

    for pkg in (tracing_pkg, helper_pkg, db_pkg, net_pkg, http_pkg, sse_pkg):
        with pytest.raises(AttributeError):
            getattr(pkg, "_does_not_exist_attr_")

    def _boom(_name: str):
        raise ModuleNotFoundError("No module named 'dep'", name="dep")

    monkeypatch.setattr(importlib, "import_module", _boom)
    cases = [
        (helper_pkg, "postgres", "sql"),
        (helper_pkg, "mongodb", "mongo"),
        (db_pkg, "mysql", "sql"),
        (net_pkg, "server", "http"),
        (http_pkg, "server", "http"),
        (sse_pkg, "SSEEvent", "http"),
        (tracing_pkg, "TracingMiddleware", "http,tracing"),
    ]
    for pkg, attr_name, extra in cases:
        with pytest.raises(ImportError, match=rf"pip install 'pypepper\[{extra}\]'"):
            pkg.__getattr__(attr_name)


def test_tracing_noop_fallback_when_otel_missing(monkeypatch):
    monkeypatch.setattr(tracing_setup, "_HAS_OTEL", False)

    assert tracing_setup.is_tracing_available() is False

    tracer = tracing_setup.get_tracer("core-only")
    with tracer.start_as_current_span("op") as span:
        span.set_attribute("k", "v")
        span.set_status("ok")
        span.record_exception(RuntimeError("x"))

    # Disabled tracing config & shutdown succeed cleanly without OpenTelemetry.
    tracing_setup.setup_from_config(SimpleNamespace(tracing=SimpleNamespace(enabled=False)))
    tracing_setup.setup_from_config(
        SimpleNamespace(tracing=SimpleNamespace(enabled=True, console=False, otlp=SimpleNamespace(enabled=False)))
    )
    tracing_setup.shutdown()

    # Actively enabling console or OTLP exporter without the extra raises ImportError.
    with pytest.raises(ImportError, match=r"pip install 'pypepper\[tracing\]'"):
        tracing_setup.setup_from_config(SimpleNamespace(tracing=SimpleNamespace(enabled=True, console=True, otlp=None)))

    with pytest.raises(ImportError, match=r"pip install 'pypepper\[tracing\]'"):
        tracing_setup.setup_from_config(
            SimpleNamespace(tracing=SimpleNamespace(enabled=True, console=False, otlp=SimpleNamespace(enabled=True)))
        )

    with pytest.raises(ImportError, match=r"pip install 'pypepper\[tracing\]'"):
        tracing_setup.setup_for_tests(object())


def test_tracing_otlp_missing_exporter_raises_import_error(monkeypatch):
    def _missing_otlp(mod_path: str, extra: str, *, feature: str | None = None, attr: str | None = None):
        raise _optional.missing_extra_error(feature or mod_path, extra)

    monkeypatch.setattr(tracing_setup, "load_optional_module", _missing_otlp)
    with pytest.raises(ImportError, match=r"pip install 'pypepper\[tracing\]'"):
        tracing_setup.setup_from_config(
            SimpleNamespace(tracing=SimpleNamespace(enabled=True, console=False, otlp=SimpleNamespace(enabled=True)))
        )
