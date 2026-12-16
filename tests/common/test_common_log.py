from pypepper.common.log import Logger, log


def test_request_id_does_not_mutate_global_logger():
    base = log.get_logger()
    bound = log.request_id("req-isolation")
    assert bound is not log
    assert log.get_logger() is base
    # Bound logger should still expose logging methods
    bound.info("isolated request log")


def test_set_log_level():
    log.set_log_level("INFO")
    from pypepper.common.log import default_log_filter

    assert default_log_filter.level == "INFO"
    log.set_log_level("TRACE")
    assert default_log_filter.level == "TRACE"


def test_logger_methods_callable():
    log.trace("TRACE")
    log.debug("DEBUG")
    log.info("INFO")
    log.warn("WARN")
    log.error("ERROR")
    assert isinstance(log, Logger)


def test_safe_username_handles_missing_passwd_entry(monkeypatch):
    import getpass
    import os

    from pypepper.common import log as log_mod

    def _missing_user() -> str:
        raise KeyError("getpwuid(): uid not found: 10001")

    monkeypatch.setattr(getpass, "getuser", _missing_user)
    fallback = log_mod._safe_username()
    expected = str(os.getuid()) if hasattr(os, "getuid") else "unknown"
    assert fallback == expected


def test_safe_hostname_fallback_on_oserror(monkeypatch):
    import socket

    from pypepper.common import log as log_mod

    monkeypatch.setattr(socket, "gethostname", lambda: (_ for _ in ()).throw(OSError("no host")))
    assert log_mod._safe_hostname() == "localhost"


def test_set_colorize_and_close_preserve_host_sinks():
    from loguru import logger

    from pypepper.common import log as log_mod

    captured: list[str] = []
    host_id = logger.add(captured.append, format="{message}", level="INFO")
    orig_colorize = bool(log_mod.config["handlers"][0]["colorize"])
    try:
        old_managed = log_mod._managed_handler_id

        log.set_colorize(False)
        assert log_mod._managed_handler_id != old_managed
        assert host_id in logger._core.handlers  # type: ignore[attr-defined]

        log.info("preserved-after-colorize")
        log._logger.complete()
        assert any("preserved-after-colorize" in line for line in captured)

        # Even if host code wipes global extra, LogLevelFilter ensures req_id fallback on records.
        logger.configure(extra={})
        pypepper_record = {"extra": {}, "level": logger.level("INFO")}
        assert log_mod.default_log_filter(pypepper_record) is True
        assert pypepper_record["extra"]["req_id"] == 0

        log.close()
        assert log_mod._managed_handler_id is None
        assert host_id in logger._core.handlers  # type: ignore[attr-defined]
    finally:
        logger.remove(host_id)
        logger.configure(extra={"req_id": 0})
        # Always re-install PyPepper's managed handler even if an assertion failed above.
        log.set_colorize(orig_colorize)
        assert log_mod._managed_handler_id is not None


def test_set_log_level_and_colorize_thread_safe():
    from concurrent.futures import ThreadPoolExecutor

    from pypepper.common import log as log_mod

    orig_level = log_mod.default_log_filter.level
    orig_colorize = bool(log_mod.config["handlers"][0]["colorize"])
    try:

        def _toggle(idx: int) -> str:
            target = "INFO" if idx % 2 == 0 else "TRACE"
            log.set_log_level(target)
            log.set_colorize(idx % 2 == 0)
            log.info(f"concurrent-{idx}")
            return str(log_mod.default_log_filter.level)

        with ThreadPoolExecutor(max_workers=6) as pool:
            levels = list(pool.map(_toggle, range(24)))
        assert len(levels) == 24
        assert set(levels) <= {"INFO", "TRACE"}
        assert log_mod._managed_handler_id is not None
    finally:
        log.set_log_level(str(orig_level))
        log.set_colorize(orig_colorize)
    assert log_mod.default_log_filter.level == orig_level
    assert bool(log_mod.config["handlers"][0]["colorize"]) is orig_colorize


def test_set_log_level_normalizes_case_and_warn_alias():
    from pypepper.common.log import default_log_filter

    try:
        log.set_log_level("info")
        assert default_log_filter.level == "INFO"

        log.set_log_level(" warn ")
        assert default_log_filter.level == "WARNING"

        log.set_log_level("WARN")
        assert default_log_filter.level == "WARNING"
    finally:
        log.set_log_level("TRACE")


def test_stdout_proxy_respects_post_import_redirection(capsys):
    log.set_log_level("INFO")
    try:
        log.info("stdout-redirect-marker")
        log._logger.complete()
        captured = capsys.readouterr()
        assert "stdout-redirect-marker" in captured.out
    finally:
        log.set_log_level("TRACE")


def test_request_id_avoids_calling_logger_init(monkeypatch):
    def _fail_init(self) -> None:
        raise AssertionError("Logger.__init__ must not run on per-request binding")

    monkeypatch.setattr(Logger, "__init__", _fail_init)
    bound = log.request_id("req-fast")
    assert bound is not log
    bound.info("fast-bound-log")
    log._logger.complete()


def test_set_log_level_ignores_non_string_and_stdout_proxy_handles_none_stdout(monkeypatch):
    import sys

    from pypepper.common.log import _stdout_proxy, default_log_filter

    orig_level = default_log_filter.level
    try:
        log.set_log_level("INFO")
        log.set_log_level(None)  # type: ignore[arg-type]
        log.set_log_level(123)  # type: ignore[arg-type]
        assert default_log_filter.level == "INFO"

        monkeypatch.setattr(sys, "stdout", None)
        assert _stdout_proxy.write("ignored") == 0
        _stdout_proxy.flush()
        assert _stdout_proxy.isatty() is False

        class _WriteFlushOnly:
            def __init__(self) -> None:
                self.written: list[str] = []
                self.flushed = False

            def write(self, data: str) -> int:
                self.written.append(data)
                return len(data)

            def flush(self) -> None:
                self.flushed = True

        minimal = _WriteFlushOnly()
        monkeypatch.setattr(sys, "stdout", minimal)
        assert _stdout_proxy.isatty() is False
        assert _stdout_proxy.write("hi") == 2
        _stdout_proxy.flush()
        assert minimal.written == ["hi"]
        assert minimal.flushed is True
    finally:
        log.set_log_level(str(orig_level))


def test_log_helpers_cover_fatal_logo_unknown_level_and_username_fallback(capsys, monkeypatch):
    import getpass
    import os

    from pypepper.common import log as log_mod
    from pypepper.common.log import LogLevel, _remove_handler_quietly, _safe_username, default_log_filter

    assert LogLevel.has_name("INFO") is True
    assert LogLevel.has_name("UNKNOWN") is False
    assert _remove_handler_quietly(None) is None

    orig_level = str(default_log_filter.level)
    try:
        log.set_log_level("INFO")
        log.set_log_level("NOT_A_REAL_LEVEL")
        assert default_log_filter.level == "INFO"

        log.fatal("fatal-event")
        log.logo("Ver=")
        log._logger.complete()
        out = capsys.readouterr().out
        assert "fatal-event" in out
        assert "Ver=" in out
    finally:
        log.set_log_level(orig_level)

    monkeypatch.setattr(getpass, "getuser", lambda: "")
    if hasattr(os, "getuid"):
        assert _safe_username() == str(os.getuid())
    monkeypatch.delattr(os, "getuid", raising=False)
    assert _safe_username() == "unknown"
    # Sanity check helper still returns str under normal env.
    monkeypatch.undo()
    assert isinstance(log_mod._safe_username(), str)
