import pytest

from pypepper.common.config import config
from pypepper.scheduler.job import Job
from pypepper.scheduler.store import (
    configure_job_store,
    get_job_store,
    reset_job_store,
    set_job_store,
    setup_from_config,
)
from pypepper.scheduler.store.interfaces import IJobStore, JobRecord
from pypepper.scheduler.store.memory import InMemoryJobStore


def _write_durable_cfg(tmp_path, name: str = "durable-jobstore.yaml"):
    cfg = tmp_path / name
    cfg.write_text(
        "scheduler:\n"
        "  jobStore:\n"
        "    backend: postgres\n"
        "    uri: postgresql+psycopg://postgres:example@localhost:5432/mock_pypepper\n"
    )
    return cfg


def _restore_memory_config() -> None:
    """Avoid leaving durable YAML in the process-wide config for later tests."""
    config.load_config("./conf/app.config.yaml")
    config.mark_scheduler_job_store_applied()


class _NonMemoryStore(IJobStore):
    """Minimal non-InMemory store for deferred / configure-before-load tests."""

    def __init__(self) -> None:
        self._rows: dict[str, JobRecord] = {}

    def put(self, record: JobRecord) -> bool:
        existing = self._rows.get(record.id)
        if existing is not None:
            record = JobRecord(
                id=record.id,
                category=record.category,
                channel_id=record.channel_id,
                status=record.status,
                created=existing.created,
                updated=record.updated,
                workflow_count=record.workflow_count,
                version=record.version,
                payload=record.payload,
            )
        self._rows[record.id] = record
        return True

    def get(self, job_id: str) -> JobRecord | None:
        return self._rows.get(job_id)

    def delete(self, job_id: str) -> None:
        self._rows.pop(job_id, None)

    def list(
        self,
        channel_id: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[JobRecord]:
        rows = list(self._rows.values())
        if channel_id is not None:
            rows = [r for r in rows if r.channel_id == channel_id]
        rows.sort(key=lambda r: (r.created, r.id))
        if limit == 0:
            return []
        return rows[offset:] if limit is None else rows[offset : offset + limit]

    def clear(self) -> None:
        self._rows.clear()


def test_load_config():
    config.load_config("./conf/app.config.yaml")
    result = config.get_yml_config()
    assert result is not None
    assert result.network.httpServer.port == 55550
    assert result.log.level == "TRACE"
    assert result.sse.maxTotalConnections == 100
    assert list(result.sse.authentication.validKeys) == []


def test_config_setting_is_instance_isolated():
    from pypepper.common.config import Config

    c1 = Config()
    c2 = Config()
    marker = object()
    c1._setting = marker
    assert c2._setting is None
    assert c1.get_yml_config() is marker
    assert c2.get_yml_config() is None


def test_load_config_does_not_configure_job_store(monkeypatch, tmp_path):
    """common.config must not import or call scheduler.store (layering)."""
    import pypepper.common.config as config_mod
    import pypepper.scheduler.store as store_mod

    with open(config_mod.__file__, encoding="utf-8") as fd:
        src = fd.read()
    assert "from pypepper.scheduler.store" not in src
    assert "import pypepper.scheduler.store" not in src

    calls: list[str] = []
    monkeypatch.setattr(
        store_mod,
        "setup_from_config",
        lambda *a, **k: calls.append("setup_from_config"),
    )
    monkeypatch.setattr(
        store_mod,
        "configure_job_store",
        lambda *a, **k: calls.append("configure_job_store"),
    )

    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))

        assert calls == []
        assert isinstance(get_job_store(), InMemoryJobStore)
        with pytest.raises(ValueError, match="setup_from_config"):
            Job().save()
        with pytest.raises(ValueError, match="setup_from_config"):
            Job.get_saved("any-id")
    finally:
        _restore_memory_config()


def test_durable_job_store_ok_after_configure(tmp_path, monkeypatch):
    """Real configure clears deferred (no stub that self-marks)."""
    import pypepper.scheduler.store as store_mod
    from pypepper.common.log import log

    store_mod.reset_job_store_mismatch_warning()
    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))

    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        with pytest.raises(ValueError, match="setup_from_config"):
            Job().save()

        configure_job_store("memory")
        assert len(warns) == 1
        assert "in-memory job store" in warns[0]
        assert "postgres" in warns[0]
        assert config._deferred_durable_job_store_backend is None

        configure_job_store("memory")
        assert len(warns) == 1

        job = Job()
        job.save()
        assert Job.get_saved(job.id) is not None
    finally:
        store_mod.reset_job_store_mismatch_warning()
        _restore_memory_config()


def test_durable_yaml_set_job_store_memory_warns_once(tmp_path, monkeypatch):
    import pypepper.scheduler.store as store_mod
    from pypepper.common.log import log

    store_mod.reset_job_store_mismatch_warning()
    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))

    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        set_job_store(InMemoryJobStore())
        assert len(warns) == 1
        assert config._deferred_durable_job_store_backend is None
        Job().save()
    finally:
        store_mod.reset_job_store_mismatch_warning()
        _restore_memory_config()


def test_reset_job_store_does_not_emit_mismatch_warn(tmp_path, monkeypatch):
    import pypepper.scheduler.store as store_mod
    from pypepper.common.log import log

    store_mod.reset_job_store_mismatch_warning()
    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))

    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        reset_job_store()
        assert warns == []
        assert config._deferred_durable_job_store_backend == "postgres"
        with pytest.raises(ValueError, match="setup_from_config"):
            Job().save()
    finally:
        store_mod.reset_job_store_mismatch_warning()
        _restore_memory_config()


def test_memory_yaml_configure_memory_does_not_warn(tmp_path, monkeypatch):
    import pypepper.scheduler.store as store_mod
    from pypepper.common.log import log

    store_mod.reset_job_store_mismatch_warning()
    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))

    cfg = tmp_path / "memory-jobstore.yaml"
    cfg.write_text("scheduler:\n  jobStore:\n    backend: memory\n")
    try:
        config.load_config(str(cfg))
        configure_job_store("memory")
        assert warns == []
        Job().save()
    finally:
        store_mod.reset_job_store_mismatch_warning()
        _restore_memory_config()


def test_yaml_declared_backend_early_returns(monkeypatch):
    """Cover _yaml_declared_job_store_backend guard paths (patch coverage)."""
    from types import SimpleNamespace

    import pypepper.scheduler.store as store_mod

    monkeypatch.setattr(config, "get_yml_config", lambda: None)
    assert store_mod._yaml_declared_job_store_backend() is None

    monkeypatch.setattr(config, "get_yml_config", lambda: SimpleNamespace())
    assert store_mod._yaml_declared_job_store_backend() is None

    monkeypatch.setattr(config, "get_yml_config", lambda: SimpleNamespace(scheduler=None))
    assert store_mod._yaml_declared_job_store_backend() is None

    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: SimpleNamespace(scheduler=SimpleNamespace(jobStore=None)),
    )
    assert store_mod._yaml_declared_job_store_backend() is None

    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: SimpleNamespace(scheduler=SimpleNamespace(jobStore=SimpleNamespace(backend=None))),
    )
    assert store_mod._yaml_declared_job_store_backend() is None

    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: SimpleNamespace(scheduler=SimpleNamespace(jobStore=SimpleNamespace(backend="   "))),
    )
    assert store_mod._yaml_declared_job_store_backend() is None


def test_durable_yaml_non_memory_store_does_not_warn(tmp_path, monkeypatch):
    import pypepper.scheduler.store as store_mod
    from pypepper.common.log import log

    store_mod.reset_job_store_mismatch_warning()
    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))

    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        set_job_store(_NonMemoryStore())
        assert warns == []
        Job().save()
    finally:
        store_mod.reset_job_store_mismatch_warning()
        _restore_memory_config()


def test_reset_clears_mismatch_warn_for_next_memory_install(tmp_path, monkeypatch):
    """reset_job_store clears one-shot so a later explicit memory install can warn again."""
    import pypepper.scheduler.store as store_mod
    from pypepper.common.log import log

    store_mod.reset_job_store_mismatch_warning()
    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))

    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        configure_job_store("memory")
        assert len(warns) == 1

        reset_job_store()
        assert config._deferred_durable_job_store_backend == "postgres"

        configure_job_store("memory")
        assert len(warns) == 2
        Job().save()
    finally:
        store_mod.reset_job_store_mismatch_warning()
        _restore_memory_config()


def test_durable_job_store_ok_after_setup_from_config(tmp_path, monkeypatch):
    """setup_from_config → configure_job_store clears deferred via set_job_store."""
    cfg = _write_durable_cfg(tmp_path)
    import pypepper.scheduler.store as store_mod

    def _fake_configure(backend, **kwargs):
        assert backend == "postgres"
        store = _NonMemoryStore()
        store_mod.set_job_store(store)
        return store

    monkeypatch.setattr(store_mod, "configure_job_store", _fake_configure)
    try:
        config.load_config(str(cfg))
        setup_from_config(config.get_yml_config())
        assert config._deferred_durable_job_store_backend is None
        Job().save()
    finally:
        _restore_memory_config()


def test_configure_before_load_does_not_false_positive(tmp_path):
    """Non-memory store already installed: durable load must not block save."""
    set_job_store(_NonMemoryStore())
    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        assert config._deferred_durable_job_store_backend == "postgres"
        job = Job()
        job.save()
        assert Job.get_saved(job.id) is not None
        assert config._deferred_durable_job_store_backend is None
    finally:
        _restore_memory_config()


def test_reload_after_setup_clears_when_non_memory_installed(tmp_path):
    set_job_store(_NonMemoryStore())
    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        j1 = Job()
        j1.save()
        assert Job.get_saved(j1.id) is not None
        assert config._deferred_durable_job_store_backend is None

        config.load_config(str(cfg))
        j2 = Job()
        j2.save()
        assert Job.get_saved(j2.id) is not None
        assert config._deferred_durable_job_store_backend is None
    finally:
        _restore_memory_config()


def test_set_job_store_clears_deferred(tmp_path):
    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        set_job_store(InMemoryJobStore())
        assert config._deferred_durable_job_store_backend is None
        Job().save()
    finally:
        _restore_memory_config()


def test_reset_job_store_rearms_deferred_fail_fast(tmp_path):
    """reset must not allow silent memory persist while YAML still declares durable."""
    cfg = _write_durable_cfg(tmp_path)
    try:
        config.load_config(str(cfg))
        configure_job_store("memory")
        Job().save()

        reset_job_store()
        assert config._deferred_durable_job_store_backend == "postgres"
        with pytest.raises(ValueError, match="setup_from_config"):
            Job().save()
        with pytest.raises(ValueError, match="setup_from_config"):
            Job.get_saved("x")
    finally:
        _restore_memory_config()


def test_load_config_memory_job_store_does_not_defer():
    config.load_config("./conf/app.config.yaml")
    assert config._deferred_durable_job_store_backend is None
    Job().save()


def test_load_config_cli_path_and_bare_flag(monkeypatch, tmp_path):
    cfg = tmp_path / "cli-config.yaml"
    cfg.write_text("log:\n  level: INFO\n  colorize: false\ncustom:\n  marker: from-cli-path\n")

    monkeypatch.setattr("sys.argv", ["prog", "-c", str(cfg), "--unrelated"])
    config.load_config()
    yml = config.get_yml_config()
    assert yml is not None
    assert yml.custom.marker == "from-cli-path"

    monkeypatch.setattr("sys.argv", ["prog", "-c"])
    # Bare -c must not open(True); falls back to default conf path.
    opened: list[str] = []
    real_open = open

    def spy_open(path, *args, **kwargs):
        opened.append(str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", spy_open)
    config.load_config()
    yml = config.get_yml_config()
    assert yml is not None
    assert opened, "expected default config path to be opened"
    assert opened[-1].endswith("conf/app.config.yaml") or "app.config.yaml" in opened[-1]
    assert "True" not in opened[-1]
    assert not hasattr(yml, "custom") or getattr(getattr(yml, "custom", None), "marker", None) != "from-cli-path"
    assert hasattr(yml, "log") and hasattr(yml.log, "level")


def test_load_empty_yaml_and_partial_log_without_colorize_and_service_info(tmp_path):
    from typing import get_type_hints

    from pypepper.common.config import YmlConfig
    from pypepper.common.log import log

    try:
        # 1. Empty YAML / comment-only YAML loads empty mapping safely without BoxError.
        empty_cfg = tmp_path / "empty.yaml"
        empty_cfg.write_text("# comment only\n", encoding="utf-8")
        config.load_config(str(empty_cfg))
        assert dict(config.get_yml_config()) == {}

        # 2. Non-mapping YAML root raises clear ValueError.
        list_cfg = tmp_path / "list.yaml"
        list_cfg.write_text("- item1\n- item2\n", encoding="utf-8")
        with pytest.raises(ValueError, match="mapping"):
            config.load_config(str(list_cfg))

        # 3. Partial `log:` omitting `colorize` applies level without raising BoxKeyError.
        partial_log_cfg = tmp_path / "partial-log.yaml"
        partial_log_cfg.write_text("log:\n  level: WARNING\n", encoding="utf-8")
        config.load_config(str(partial_log_cfg))
        from pypepper.common.log import default_log_filter

        assert default_log_filter.level == "WARNING"

        # 4. YmlConfig and ConfNetwork typed schemas include serviceInfo & graceful/proxy fields.
        from pypepper.common.config import ConfNetwork

        hints = get_type_hints(YmlConfig)
        assert "serviceInfo" in hints
        net_hints = get_type_hints(ConfNetwork)
        assert "gracefulShutdownTimeoutSeconds" in net_hints
        assert "forwardedAllowIps" in net_hints
    finally:
        _restore_memory_config()
        log.set_log_level("TRACE")


def test_config_load_and_read_are_thread_safe(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from pypepper.common.config import Config
    from pypepper.common.log import log

    cfg_a = tmp_path / "a.yaml"
    cfg_a.write_text("custom:\n  which: a\nlog:\n  level: INFO\n", encoding="utf-8")
    cfg_b = tmp_path / "b.yaml"
    cfg_b.write_text("custom:\n  which: b\nscheduler:\n  jobStore:\n    backend: postgres\n", encoding="utf-8")

    local_cfg = Config()
    errors: list[BaseException] = []

    def _op(idx: int) -> None:
        try:
            if idx % 2 == 0:
                local_cfg.load_config(str(cfg_a))
                yml = local_cfg.get_yml_config()
                assert yml is not None
            else:
                local_cfg.load_config(str(cfg_b))
                local_cfg.ensure_scheduler_job_store_applied(using_default_memory_store=False)
        except BaseException as exc:
            errors.append(exc)

    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(_op, range(24)))
        assert errors == []
    finally:
        log.set_log_level("TRACE")


def test_load_config_failure_does_not_tear_state(tmp_path, monkeypatch):
    from pypepper.common.config import Config
    from pypepper.common.log import default_log_filter, log
    from pypepper.common.tracing import setup as tracing_setup

    good_cfg = tmp_path / "good.yaml"
    good_cfg.write_text("log:\n  level: INFO\ncustom:\n  env: prod\n", encoding="utf-8")

    bad_cfg = tmp_path / "bad-tracing.yaml"
    bad_cfg.write_text(
        "log:\n  level: ERROR\nscheduler:\n  jobStore:\n    backend: postgres\ncustom:\n  env: broken\n",
        encoding="utf-8",
    )

    local_cfg = Config()
    local_cfg.load_config(str(good_cfg))
    orig_level = default_log_filter.level

    def _boom(_setting):
        raise ImportError("simulated missing tracing extra")

    monkeypatch.setattr(tracing_setup, "setup_from_config", _boom)
    try:
        with pytest.raises(ImportError, match="missing tracing extra"):
            local_cfg.load_config(str(bad_cfg))
        yml = local_cfg.get_yml_config()
        assert yml is not None
        assert yml.custom.env == "prod"
        assert default_log_filter.level == orig_level
        assert local_cfg._deferred_durable_job_store_backend is None
    finally:
        log.set_log_level("TRACE")


def test_load_config_tracing_flush_does_not_block_readers(tmp_path, monkeypatch):
    import threading

    from pypepper.common.config import Config
    from pypepper.common.tracing import setup as tracing_setup

    cfg_a = tmp_path / "a.yaml"
    cfg_a.write_text("custom:\n  which: a\n", encoding="utf-8")
    cfg_b = tmp_path / "b.yaml"
    cfg_b.write_text("custom:\n  which: b\n", encoding="utf-8")

    local_cfg = Config()
    local_cfg.load_config(str(cfg_a))

    entered_setup = threading.Event()
    release_setup = threading.Event()

    def _slow_setup(_setting):
        entered_setup.set()
        assert release_setup.wait(timeout=2.0)

    monkeypatch.setattr(tracing_setup, "setup_from_config", _slow_setup)

    load_err: list[BaseException] = []

    def _writer() -> None:
        try:
            local_cfg.load_config(str(cfg_b))
        except BaseException as exc:
            load_err.append(exc)

    t = threading.Thread(target=_writer)
    t.start()
    try:
        assert entered_setup.wait(timeout=1.0) is True
        # Reader must still obtain existing config immediately without blocking on slow tracing setup.
        read_done = threading.Event()

        def _reader() -> None:
            yml = local_cfg.get_yml_config()
            assert yml is not None
            assert yml.custom.which == "a"
            read_done.set()

        r = threading.Thread(target=_reader)
        r.start()
        assert read_done.wait(timeout=0.5) is True
        r.join(timeout=1.0)
    finally:
        release_setup.set()
        t.join(timeout=2.0)

    assert load_err == []
    yml = local_cfg.get_yml_config()
    assert yml is not None
    assert yml.custom.which == "b"


def test_load_config_does_not_hijack_cli_help(monkeypatch, tmp_path):
    cfg = tmp_path / "cli-help.yaml"
    cfg.write_text("custom:\n  ok: true\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["prog", "--help", "-c", str(cfg)])
    config.load_config()
    yml = config.require_yml_config()
    assert yml.custom.ok is True
    _restore_memory_config()


def test_require_yml_config_raises_when_unloaded():
    from pypepper.common.config import Config

    local_cfg = Config()
    with pytest.raises(RuntimeError, match="not loaded"):
        local_cfg.require_yml_config()


def test_load_config_partial_log_and_scheduler_sections(tmp_path):
    from pypepper.common.config import Config
    from pypepper.common.log import config as log_cfg
    from pypepper.common.log import default_log_filter, log

    orig_level = str(default_log_filter.level)
    orig_colorize = bool(log_cfg["handlers"][0]["colorize"])
    try:
        # log section with colorize only (no level), plus scheduler without jobStore / backend.
        cfg_no_jobstore = tmp_path / "partial-1.yaml"
        cfg_no_jobstore.write_text("log:\n  colorize: false\nscheduler: {}\n", encoding="utf-8")
        local_cfg = Config()
        local_cfg.load_config(str(cfg_no_jobstore))
        assert local_cfg._deferred_durable_job_store_backend is None
        assert bool(log_cfg["handlers"][0]["colorize"]) is False
        assert str(default_log_filter.level) == orig_level

        cfg_no_backend = tmp_path / "partial-2.yaml"
        cfg_no_backend.write_text("scheduler:\n  jobStore: {}\n", encoding="utf-8")
        local_cfg.load_config(str(cfg_no_backend))
        assert local_cfg._deferred_durable_job_store_backend is None
    finally:
        log.set_log_level(orig_level)
        log.set_colorize(orig_colorize)
