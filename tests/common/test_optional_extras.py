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
            _ = pkg._does_not_exist_attr_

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


def test_lazy_exports_cache_dir_and_do_not_mask_internal_errors(monkeypatch):
    import sys
    from types import ModuleType

    pkg_name = "pypepper._test_lazy_pkg_tmp"
    pkg = ModuleType(pkg_name)
    exports = {"cached_json": _optional.LazyExport("json", "all")}
    pkg.__getattr__ = _optional.make_lazy_getattr(pkg_name, exports)  # type: ignore[attr-defined]
    pkg.__dir__ = _optional.make_lazy_dir(pkg_name, exports)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, pkg_name, pkg)

    assert "cached_json" in dir(pkg)

    import_calls = 0
    real_import = importlib.import_module

    def _counting_import(name: str):
        nonlocal import_calls
        import_calls += 1
        return real_import(name)

    monkeypatch.setattr(importlib, "import_module", _counting_import)
    assert pkg.cached_json is real_import("json")
    import_calls = 0
    assert "cached_json" in pkg.__dict__
    assert pkg.cached_json.dumps({"ok": True}) == '{"ok": true}'
    assert import_calls == 0

    def _internal_boom(_name: str):
        raise ModuleNotFoundError("No module named 'pypepper.missing_internal'", name="pypepper.missing_internal")

    monkeypatch.setattr(importlib, "import_module", _internal_boom)
    with pytest.raises(ModuleNotFoundError, match="pypepper.missing_internal"):
        _optional.load_optional_module("pypepper.helper.db.mysql", "sql")

    def _core_boom(_name: str):
        raise ModuleNotFoundError("No module named 'yaml'", name="yaml")

    monkeypatch.setattr(importlib, "import_module", _core_boom)
    with pytest.raises(ModuleNotFoundError, match="yaml"):
        _optional.load_optional_module("pypepper.helper.db.mysql", "sql")

    def _direct_optional_boom(_name: str):
        raise ModuleNotFoundError(
            "No module named 'opentelemetry.exporter.otlp.proto.http.trace_exporter'",
            name="opentelemetry.exporter.otlp.proto.http.trace_exporter",
        )

    monkeypatch.setattr(importlib, "import_module", _direct_optional_boom)
    with pytest.raises(ImportError, match="otel") as exc_info:
        _optional.load_optional_module(
            "opentelemetry.exporter.otlp.proto.http.trace_exporter",
            "otel",
        )
    assert type(exc_info.value) is ImportError


def _run_mypy_snippet(empty_cfg, body: str) -> tuple[str, str, int]:
    from mypy import api

    preamble = (
        "import pypepper.helper as h\n"
        "import pypepper.helper.db as db\n"
        "import pypepper.network as net\n"
        "import pypepper.network.http as http\n"
        "import pypepper.network.http.sse as sse\n"
        "import pypepper.common.tracing as tr\n"
    )
    return api.run(
        [
            "--config-file",
            str(empty_cfg),
            "--show-error-codes",
            "--follow-imports=silent",
            "-c",
            preamble + body,
        ]
    )


def test_pep562_packages_reject_unknown_attributes_in_mypy(tmp_path):
    empty_cfg = tmp_path / "mypy.ini"
    empty_cfg.write_text("[mypy]\n", encoding="utf-8")

    bad_out, bad_err, bad_rc = _run_mypy_snippet(
        empty_cfg,
        (
            "_ = h.totally_fake_attribute_xyz\n"
            "_ = db.totally_fake_attribute_xyz\n"
            "_ = net.totally_fake_attribute_xyz\n"
            "_ = http.totally_fake_attribute_xyz\n"
            "_ = sse.totally_fake_attribute_xyz\n"
            "_ = tr.totally_fake_attribute_xyz\n"
        ),
    )
    assert bad_rc == 1, bad_err
    assert bad_out.count("attr-defined") == 6

    ok_out, ok_err, ok_rc = _run_mypy_snippet(
        empty_cfg,
        "_ = (h.mysql, db.postgres, net.server, http.server, sse.SSEEvent, tr.TracingMiddleware)\n",
    )
    assert ok_rc == 0, ok_out or ok_err


def test_stdlib_missing_module_is_not_masked_as_missing_extra(monkeypatch):
    import sys

    def _stdlib_boom(_name: str):
        raise ModuleNotFoundError("No module named 'sqlite3'", name="sqlite3")

    monkeypatch.setattr(importlib, "import_module", _stdlib_boom)
    with pytest.raises(ModuleNotFoundError, match="sqlite3"):
        _optional.load_optional_module("pypepper.helper.db.mysql", "sql")

    def _anonymous_boom(_name: str):
        raise ModuleNotFoundError("anonymous module error")

    monkeypatch.setattr(importlib, "import_module", _anonymous_boom)
    with pytest.raises(ModuleNotFoundError, match="anonymous module error"):
        _optional.load_optional_module("pypepper.helper.db.mysql", "sql")

    assert _optional._should_translate_missing(ModuleNotFoundError("x", name="")) is False

    # Accessing a lazy export when package_name is absent from sys.modules skips caching cleanly.
    monkeypatch.undo()
    orphan_getter = _optional.make_lazy_getattr(
        "pypepper._nonexistent_pkg_for_test",
        {"mod_json": _optional.LazyExport("json", "all")},
    )
    assert "pypepper._nonexistent_pkg_for_test" not in sys.modules
    assert orphan_getter("mod_json").__name__ == "json"
