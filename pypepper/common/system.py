"""Graceful signal handling and idempotent process shutdown hooks."""

from __future__ import annotations

import atexit
import contextlib
import os
import signal
import sys
import threading
import time
import types
from collections.abc import Callable
from typing import Any, NoReturn

from pypepper.common.log import log

_WAIT_SLICE_SECONDS = 0.05

signals: list[signal.Signals] = [
    signal.SIGINT,
    signal.SIGTERM,
]
if hasattr(signal, "SIGHUP"):
    signals.append(signal.SIGHUP)


class _SignalSafeEvent(threading.Event):
    """threading.Event variant whose signal-frame notification never blocks on _cond's non-reentrant lock."""

    def __init__(self) -> None:
        super().__init__()
        self._state_lock = threading.Lock()
        self._state_cond = threading.Condition(self._state_lock)
        self._flag_val = False
        self._missed_notify = False

    def _flush_missed_notify_locked(self) -> None:
        """Broadcast any signal notification deferred because _state_lock was contended."""
        if self._missed_notify:
            self._missed_notify = False
            self._state_cond.notify_all()

    def is_set(self) -> bool:
        return self._flag_val

    def set(self) -> None:
        with self._state_cond:
            self._flag_val = True
            self._missed_notify = False
            self._state_cond.notify_all()

    def set_from_signal(self) -> None:
        """Set the event from a POSIX signal handler without blocking on a held lock."""
        self._flag_val = True
        if self._state_lock.acquire(blocking=False):
            try:
                self._missed_notify = False
                self._state_cond.notify_all()
            finally:
                self._state_lock.release()
        else:
            # Lock holder (often this same interrupted thread) or bounded wait will observe and notify.
            self._missed_notify = True

    def clear(self) -> None:
        with self._state_cond:
            self._flag_val = False
            self._missed_notify = False

    def wait(self, timeout: float | None = None) -> bool:
        if self._flag_val:
            return True
        with self._state_cond:
            try:
                deadline = None if timeout is None else time.monotonic() + timeout
                while not self._flag_val:
                    if deadline is None:
                        # Bounded slice ensures a rare 1ns signal race on _state_lock still wakes promptly.
                        self._state_cond.wait(timeout=_WAIT_SLICE_SECONDS)
                    else:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._state_cond.wait(timeout=min(remaining, _WAIT_SLICE_SECONDS))
                return self._flag_val
            finally:
                self._flush_missed_notify_locked()


_shutdown_event = _SignalSafeEvent()
_shutting_down = False
_hooks_lock = threading.Lock()
_shutdown_hooks: list[Callable[[], None]] = []
_hooks_executed = False
_atexit_registered = False
_last_signal: int | None = None
_previous_handlers: dict[signal.Signals, Any] = {}


def _ensure_atexit_registered() -> None:
    """Register run_shutdown_hooks with atexit once (caller must hold _hooks_lock)."""
    global _atexit_registered
    if not _atexit_registered:
        atexit.register(run_shutdown_hooks)
        _atexit_registered = True


def _prioritize_shutdown_atexit() -> None:
    """Keep run_shutdown_hooks at the top of LIFO atexit so user hooks run before tracing shutdown."""
    with _hooks_lock:
        if _atexit_registered:
            atexit.unregister(run_shutdown_hooks)
            atexit.register(run_shutdown_hooks)


def is_shutting_down() -> bool:
    """Return True once a shutdown signal or explicit shutdown has been requested."""
    return _shutting_down or _shutdown_event.is_set()


def get_shutdown_event() -> threading.Event:
    """Return the process-wide shutdown Event for cooperative loops."""
    return _shutdown_event


def on_shutdown(callback: Callable[[], None]) -> None:
    """Register a cleanup callback to run in LIFO order before tracing/log shutdown."""
    if not callable(callback):
        raise ValueError("shutdown callback must be callable")
    with _hooks_lock:
        if _hooks_executed:
            raise RuntimeError("cannot register shutdown hook after shutdown hooks have executed")
        _shutdown_hooks.append(callback)
        _ensure_atexit_registered()


def run_shutdown_hooks() -> None:
    """Idempotently run user shutdown hooks (LIFO), then flush tracing and close logs."""
    global _hooks_executed
    with _hooks_lock:
        if _hooks_executed:
            return
        _hooks_executed = True
        hooks = list(reversed(_shutdown_hooks))

    try:
        for hook in hooks:
            try:
                hook()
            except Exception as exc:
                log.error("Shutdown hook failed: {}", exc)
    finally:
        from pypepper.common.tracing import shutdown as tracing_shutdown

        try:
            tracing_shutdown()
        except Exception as exc:
            log.error("Tracing shutdown failed: {}", exc)
        finally:
            log.close()


def shutdown(exit_code: int = 0) -> NoReturn:
    """Trigger graceful shutdown hooks and exit with ``exit_code`` (default 0)."""
    global _shutting_down
    _shutting_down = True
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
    global _last_signal, _shutting_down
    if _shutting_down:
        os._exit(128 + signal_number)
        return
    _shutting_down = True
    _last_signal = signal_number
    _shutdown_event.set_from_signal()
    raise SystemExit(0)


def _restore_signal_handlers_locked(
    pairs: list[tuple[signal.Signals, Any]],
    *,
    suppress_errors: tuple[type[BaseException], ...],
) -> None:
    """Restore recorded signal handlers under ``_hooks_lock`` safely (skips ``None``)."""
    for sig, prev in pairs:
        if prev is not None:
            with contextlib.suppress(*suppress_errors):
                signal.signal(sig, prev)
        _previous_handlers.pop(sig, None)


def handle_signals() -> None:
    """Register signal handlers and ensure shutdown hooks run on normal process exit."""
    newly_set: list[tuple[signal.Signals, Any]] = []
    with _hooks_lock:
        try:
            for sig in signals:
                prev = signal.signal(sig, handler)
                if prev is not handler:
                    newly_set.append((sig, prev))
                    if sig not in _previous_handlers:
                        _previous_handlers[sig] = prev
        except BaseException:
            _restore_signal_handlers_locked(list(reversed(newly_set)), suppress_errors=(Exception,))
            raise

        _ensure_atexit_registered()


def reset_shutdown_state() -> None:
    """Reset shutdown state, hooks, atexit registration, and restored signal handlers (tests)."""
    global _atexit_registered, _hooks_executed, _last_signal, _shutting_down
    with _hooks_lock:
        _restore_signal_handlers_locked(list(_previous_handlers.items()), suppress_errors=(ValueError, TypeError))
        if _atexit_registered:
            atexit.unregister(run_shutdown_hooks)
            _atexit_registered = False
        _shutdown_hooks.clear()
        _hooks_executed = False
        _last_signal = None
        _shutting_down = False
    _shutdown_event.clear()
