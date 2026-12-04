"""Graceful signal handling and idempotent process shutdown hooks."""

from __future__ import annotations

import atexit
import os
import signal
import sys
import threading
import types
from collections.abc import Callable
from typing import NoReturn

from pypepper.common.log import log

signals: list[signal.Signals] = [
    signal.SIGINT,
    signal.SIGTERM,
]
if hasattr(signal, "SIGHUP"):
    signals.append(signal.SIGHUP)

_shutdown_event = threading.Event()
_hooks_lock = threading.Lock()
_shutdown_hooks: list[Callable[[], None]] = []
_hooks_executed = False
_atexit_registered = False
_last_signal: int | None = None


def is_shutting_down() -> bool:
    """Return True once a shutdown signal or explicit shutdown has been requested."""
    return _shutdown_event.is_set()


def get_shutdown_event() -> threading.Event:
    """Return the process-wide shutdown Event for cooperative loops."""
    return _shutdown_event


def on_shutdown(callback: Callable[[], None]) -> None:
    """Register a cleanup callback to run in LIFO order before tracing/log shutdown."""
    if not callable(callback):
        raise ValueError("shutdown callback must be callable")
    with _hooks_lock:
        _shutdown_hooks.append(callback)


def run_shutdown_hooks() -> None:
    """Idempotently run user shutdown hooks (LIFO), then flush tracing and close logs."""
    global _hooks_executed
    with _hooks_lock:
        if _hooks_executed:
            return
        _hooks_executed = True
        hooks = list(reversed(_shutdown_hooks))

    for hook in hooks:
        try:
            hook()
        except Exception as exc:
            log.error("Shutdown hook failed: {}", exc)

    from pypepper.common.tracing import shutdown as tracing_shutdown

    try:
        tracing_shutdown()
    except Exception as exc:
        log.error("Tracing shutdown failed: {}", exc)

    log.close()


def shutdown(exit_code: int = 0) -> NoReturn:
    """Trigger graceful shutdown hooks and exit with ``exit_code`` (default 0)."""
    _shutdown_event.set()
    run_shutdown_hooks()
    sys.exit(exit_code)


def handler(signal_number: int, frame: types.FrameType | None) -> None:
    """
    POSIX-safe signal handler.

    First signal marks shutdown and raises ``SystemExit(0)`` so ``finally`` blocks
    and ``atexit`` hooks (tracing flush + log close) run outside the signal frame.
    A second signal forces immediate exit via ``os._exit(128 + signal_number)``.
    """
    global _last_signal
    if _shutdown_event.is_set():
        os._exit(128 + signal_number)
        return
    _last_signal = signal_number
    _shutdown_event.set()
    raise SystemExit(0)


def handle_signals() -> None:
    """Register signal handlers and ensure shutdown hooks run on normal process exit."""
    global _atexit_registered
    with _hooks_lock:
        if not _atexit_registered:
            atexit.register(run_shutdown_hooks)
            _atexit_registered = True

    for sig in signals:
        signal.signal(sig, handler)


def reset_shutdown_state() -> None:
    """Reset shutdown state and hooks (tests)."""
    global _hooks_executed, _last_signal
    with _hooks_lock:
        _shutdown_hooks.clear()
        _hooks_executed = False
        _last_signal = None
    _shutdown_event.clear()
