"""Loguru-based process logger helpers."""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import socket
import sys
from enum import StrEnum
from string import Template
from threading import RLock
from typing import Any

from loguru import logger

from pypepper.common.version import version

_log_lock = RLock()
_managed_handler_id: int | None = None


def _safe_hostname() -> str:
    try:
        return socket.gethostname() or "localhost"
    except OSError:
        return "localhost"


def _safe_username() -> str:
    try:
        user = getpass.getuser()
        if user:
            return user
    except (KeyError, OSError, ImportError, ModuleNotFoundError):
        pass
    if hasattr(os, "getuid"):
        return str(os.getuid())
    return "unknown"


class LogLevel(StrEnum):
    """
    Log level
    """

    TRACE = "TRACE"
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    FATAL = "FATAL"

    @classmethod
    def has_name(cls, name: str) -> bool:
        """
        Check if the name is in LogLevel
        :param name: log level name
        :return: result
        """

        return name in cls.__members__

    @classmethod
    def has_value(cls, value: str) -> bool:
        """
        Check if the value is in LogLevel
        :param value: log level value
        :return: result
        """

        return value in cls.__members__.values()


class LogLevelFilter:
    """
    Log level filter
    """

    def __init__(self, level: str | LogLevel) -> None:
        self.level: str | LogLevel = level

    def __call__(self, record: Any) -> bool:
        record["extra"].setdefault("req_id", 0)
        with _log_lock:
            target = self.level
        level_no = logger.level(target).no
        return bool(record["level"].no >= level_no)


class _StdoutProxy:
    """Dynamic stream proxy forwarding to current ``sys.stdout`` (capsys/redirect safe)."""

    def write(self, data: str) -> int:
        stream = sys.stdout
        if stream is None:
            return 0
        return stream.write(data)

    def flush(self) -> None:
        stream = sys.stdout
        if stream is not None:
            stream.flush()

    def isatty(self) -> bool:
        stream = sys.stdout
        isatty_fn = getattr(stream, "isatty", None)
        return bool(callable(isatty_fn) and isatty_fn())


_stdout_proxy = _StdoutProxy()

# Default log filter
default_log_filter = LogLevelFilter(LogLevel.TRACE)

# Log format
log_fmt = (
    "[<green>{time:YYYY-MM-DDTHH:mm:ss.SSSZ}</green>][<level>{level:<8}</level>][<cyan>$host:$user</cyan>]"
    "[<cyan>pid:{process}|tid:{thread}</cyan>][<cyan>{file.path}:{line}</cyan>]"
    "[<cyan>{module}.{function}</cyan>][<magenta>{extra[req_id]}</magenta>][<level>{message}</level>]"
)

# Template of log format
log_format_template = Template(log_fmt).substitute(host=_safe_hostname(), user=_safe_username())

# Log default config
config: dict[str, Any] = {
    "handlers": [
        {
            "sink": _stdout_proxy,
            # Log format
            "format": log_format_template,
            # Default log level
            "level": LogLevel.TRACE,
            # Adds colors to logs
            "colorize": True,
            # Enqueue the messages to ensure logs integrity
            # Ref: https://loguru.readthedocs.io/en/stable/overview.html#asynchronous-thread-safe-multiprocess-safe
            "enqueue": True,
            # Default log filter
            "filter": default_log_filter,
        },
    ],
    "levels": [
        dict(name="FATAL", no=60, icon="☠", color="<RED><bold>"),
    ],
    "extra": {
        # Default request ID
        "req_id": 0,
    },
}


def _ensure_fatal_level_locked() -> None:
    try:
        logger.level("FATAL")
    except ValueError:
        for level_cfg in config["levels"]:
            logger.level(**level_cfg)


def _remove_handler_quietly(handler_id: int | None) -> None:
    if handler_id is None:
        return
    with contextlib.suppress(ValueError):
        logger.remove(handler_id)


def _install_managed_handler_locked(*, remove_initial_default: bool = False) -> int:
    global _managed_handler_id

    if remove_initial_default:
        # Drop Loguru's built-in default stderr handler 0 only if still present;
        # keep any custom host sinks added prior to importing pypepper.common.log.
        _remove_handler_quietly(0)

    _ensure_fatal_level_locked()
    old_handler_id = _managed_handler_id
    handler_cfg = dict(config["handlers"][0])
    # Install replacement handler before removing old_handler_id so concurrent logs are not dropped.
    new_handler_id = logger.add(**handler_cfg)
    _managed_handler_id = new_handler_id
    if old_handler_id is not None and old_handler_id != new_handler_id:
        _remove_handler_quietly(old_handler_id)
    return new_handler_id


with _log_lock:
    _install_managed_handler_locked(remove_initial_default=True)


class Logger:
    """Thread-safe Loguru wrapper owning only PyPepper's managed handler."""

    def __init__(self) -> None:
        self._logger = logger.opt(depth=1).bind(req_id=0)

    def get_logger(self) -> Any:
        return self._logger

    def request_id(self, req_id: Any = 0) -> Logger:
        """
        Return a temporary logger bound with request id.
        Does not mutate the process-wide logger singleton.
        """
        bound = type(self).__new__(type(self))
        bound._logger = self._logger.bind(req_id=req_id)
        return bound

    def logo(self, msg: str) -> None:
        msg += json.dumps(version.get_version_info(), indent=4)
        self._logger.info(msg)

    # Severity: 5
    def trace(self, msg: str, *args: Any, **kwargs: Any) -> None:
        self._logger.trace(msg, *args, **kwargs)

    # Severity: 10
    def debug(self, msg: str, *args: Any, **kwargs: Any) -> None:
        self._logger.debug(msg, *args, **kwargs)

    # Severity: 20
    def info(self, msg: str, *args: Any, **kwargs: Any) -> None:
        self._logger.info(msg, *args, **kwargs)

    # Severity: 30
    def warn(self, msg: str, *args: Any, **kwargs: Any) -> None:
        self._logger.warning(msg, *args, **kwargs)

    # Severity: 40
    def error(self, msg: str, *args: Any, **kwargs: Any) -> None:
        self._logger.error(msg, *args, **kwargs)

    # Severity: 60
    def fatal(self, msg: str, *args: Any, **kwargs: Any) -> None:
        self._logger.log(LogLevel.FATAL, msg, *args, **kwargs)

    def close(self) -> None:
        global _managed_handler_id
        self._logger.complete()
        with _log_lock:
            _remove_handler_quietly(_managed_handler_id)
            _managed_handler_id = None

    @staticmethod
    def set_log_level(level: str) -> None:
        if not isinstance(level, str):
            return
        normalized = level.strip().upper()
        if normalized == "WARN":
            normalized = LogLevel.WARNING
        with _log_lock:
            if LogLevel.has_value(normalized):
                default_log_filter.level = normalized

    @staticmethod
    def set_colorize(colorize: bool = True) -> None:
        with _log_lock:
            config["handlers"][0]["colorize"] = bool(colorize)
            _install_managed_handler_locked(remove_initial_default=False)

    @staticmethod
    def reset() -> None:
        """Restore default log filter level, colorize mode, and managed handler."""
        with _log_lock:
            default_log_filter.level = LogLevel.TRACE
            config["handlers"][0]["colorize"] = True
            logger.configure(extra={"req_id": 0})
            _install_managed_handler_locked(remove_initial_default=False)


log = Logger()
