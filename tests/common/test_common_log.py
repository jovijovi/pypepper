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
