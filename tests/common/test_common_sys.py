import atexit
import os
import signal
import threading
from types import SimpleNamespace

import pytest

from pypepper.common import system


def test_handle_signals_registers_handlers():
    orig_int = signal.getsignal(signal.SIGINT)
    orig_term = signal.getsignal(signal.SIGTERM)
    system.handle_signals()
    assert signal.getsignal(signal.SIGINT) is system.handler
    assert signal.getsignal(signal.SIGTERM) is system.handler
    system.reset_shutdown_state()
    assert signal.getsignal(signal.SIGINT) is orig_int
    assert signal.getsignal(signal.SIGTERM) is orig_term


def test_handle_signals_from_worker_thread_does_not_register_atexit(monkeypatch):
    system._atexit_registered = False
    registered: list[object] = []
    monkeypatch.setattr(atexit, "register", lambda fn: registered.append(fn) or fn)

    errors: list[BaseException] = []

    def _worker() -> None:
        try:
            system.handle_signals()
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=2.0)

    assert len(errors) == 1
    assert isinstance(errors[0], ValueError)
    assert system._atexit_registered is False
    assert registered == []


def test_handle_signals_mid_loop_failure_rolls_back_prior_handlers(monkeypatch):
    system._atexit_registered = False
    registered: list[object] = []
    monkeypatch.setattr(atexit, "register", lambda fn: registered.append(fn) or fn)

    orig_first = signal.getsignal(system.signals[0])
    orig_signal_fn = signal.signal

    def _fail_on_second(sig, fn):
        if sig == system.signals[1] and fn is system.handler:
            raise ValueError("simulated second-signal failure")
        return orig_signal_fn(sig, fn)

    monkeypatch.setattr(signal, "signal", _fail_on_second)
    with pytest.raises(ValueError, match="second-signal failure"):
        system.handle_signals()

    # First signal handler was restored and _atexit_registered stayed False.
    assert signal.getsignal(system.signals[0]) is orig_first
    assert system._atexit_registered is False
    assert system._previous_handlers == {}
    assert registered == []


def test_handler_first_signal_sets_flag_and_raises_system_exit_zero():
    assert system.is_shutting_down() is False
    assert system._last_signal is None

    with pytest.raises(SystemExit) as exc_info:
        system.handler(signal.SIGTERM, None)

    assert exc_info.value.code == 0
    assert system.is_shutting_down() is True
    assert system.get_shutdown_event().is_set() is True
    assert system._last_signal == signal.SIGTERM


def test_handler_does_not_deadlock_when_wait_lock_held(monkeypatch):
    exited: list[int] = []
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))

    # Simulate a signal interrupting the main thread while _state_lock is already held
    # inside get_shutdown_event().wait().
    evt = system.get_shutdown_event()
    with evt._state_lock:  # type: ignore[attr-defined]
        with pytest.raises(SystemExit) as exc_info:
            system.handler(signal.SIGTERM, None)
        assert exc_info.value.code == 0
        assert system.is_shutting_down() is True
        assert evt.is_set() is True

        # Second signal must still immediately invoke os._exit even if lock is held.
        system.handler(signal.SIGTERM, None)

    assert exited == [128 + signal.SIGTERM]


def test_shutdown_event_wait_timeout_and_cross_thread_wakeup():
    evt = system.get_shutdown_event()
    assert evt.wait(timeout=0.01) is False

    def _setter() -> None:
        evt.set_from_signal()  # type: ignore[attr-defined]

    t = threading.Timer(0.02, _setter)
    t.start()
    try:
        assert evt.wait(timeout=1.0) is True
        assert evt.is_set() is True
    finally:
        t.join(timeout=1.0)


def test_shutdown_event_wait_none_wakes_even_after_contended_signal():
    evt = system.get_shutdown_event()
    waiter_started = threading.Event()
    waiter_done = threading.Event()

    def _waiter() -> None:
        waiter_started.set()
        if evt.wait(timeout=None):
            waiter_done.set()

    t = threading.Thread(target=_waiter)
    t.start()
    assert waiter_started.wait(timeout=1.0) is True

    # Simulate _state_lock held during signal delivery: set_from_signal marks _missed_notify.
    with evt._state_lock:  # type: ignore[attr-defined]
        evt.set_from_signal()  # type: ignore[attr-defined]
        assert evt._missed_notify is True  # type: ignore[attr-defined]

    # Waiter wakes promptly via bounded wait / flush even though notify was deferred.
    assert waiter_done.wait(timeout=1.0) is True
    t.join(timeout=1.0)


def test_handler_second_signal_forces_immediate_exit(monkeypatch):
    exited: list[int] = []
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))

    with pytest.raises(SystemExit):
        system.handler(signal.SIGINT, None)

    system.handler(signal.SIGINT, None)
    assert exited == [128 + signal.SIGINT]


def test_on_shutdown_rejects_non_callable_and_late_registration():
    with pytest.raises(ValueError, match="callable"):
        system.on_shutdown("not-callable")  # type: ignore[arg-type]

    system.run_shutdown_hooks()
    with pytest.raises(RuntimeError, match="after shutdown hooks"):
        system.on_shutdown(lambda: None)


def test_on_shutdown_registers_atexit_without_handle_signals(monkeypatch):
    system._atexit_registered = False
    registered: list[object] = []
    monkeypatch.setattr(atexit, "register", lambda fn: registered.append(fn) or fn)

    system.on_shutdown(lambda: None)
    assert system._atexit_registered is True
    assert registered == [system.run_shutdown_hooks]


def test_run_shutdown_hooks_lifo_idempotent_and_resilient(monkeypatch):
    from pypepper.common import tracing
    from pypepper.common.log import log

    order: list[str] = []

    def first() -> None:
        order.append("first")

    def boom() -> None:
        order.append("boom")
        raise RuntimeError("hook-error")

    def third() -> None:
        order.append("third")

    system.on_shutdown(first)
    system.on_shutdown(boom)
    system.on_shutdown(third)

    monkeypatch.setattr(tracing, "shutdown", lambda: order.append("tracing"))
    monkeypatch.setattr(log, "close", lambda: order.append("log"))

    system.run_shutdown_hooks()
    # Second call is a no-op (idempotent).
    system.run_shutdown_hooks()

    assert order == ["third", "boom", "first", "tracing", "log"]


def test_run_shutdown_hooks_still_flushes_tracing_and_log_on_base_exception(monkeypatch):
    from pypepper.common import tracing
    from pypepper.common.log import log

    class _AbortHook(BaseException):
        pass

    order: list[str] = []

    def abort_hook() -> None:
        order.append("hook")
        raise _AbortHook("abort")

    system.on_shutdown(abort_hook)
    monkeypatch.setattr(tracing, "shutdown", lambda: order.append("tracing"))
    monkeypatch.setattr(log, "close", lambda: order.append("log"))

    with pytest.raises(_AbortHook):
        system.run_shutdown_hooks()

    assert order == ["hook", "tracing", "log"]


def test_atexit_order_runs_user_hooks_before_tracing_shutdown(monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider

    from pypepper.common.tracing import setup as tracing_setup

    atexit_stack: list[object] = []

    def _fake_register(fn):
        atexit_stack.append(fn)
        return fn

    def _fake_unregister(fn):
        atexit_stack[:] = [item for item in atexit_stack if item is not fn]

    events: list[str] = []
    orig_provider_shutdown = TracerProvider.shutdown

    def _tracked_provider_shutdown(self) -> None:
        events.append("provider.shutdown")
        orig_provider_shutdown(self)

    monkeypatch.setattr(atexit, "register", _fake_register)
    monkeypatch.setattr(atexit, "unregister", _fake_unregister)
    monkeypatch.setattr(TracerProvider, "shutdown", _tracked_provider_shutdown)
    monkeypatch.setattr(system, "_atexit_registered", False)
    monkeypatch.setattr(tracing_setup, "_atexit_registered", False)

    system.handle_signals()
    system.on_shutdown(lambda: events.append("user-hook"))
    tracing_setup.setup_from_config(
        SimpleNamespace(
            tracing=SimpleNamespace(
                enabled=True,
                serviceName="atexit-order-test",
                console=True,
                otlp=SimpleNamespace(enabled=False),
            )
        )
    )
    try:
        # In LIFO atexit order, the last registered callback runs first.
        assert tracing_setup.shutdown in atexit_stack
        assert atexit_stack[-1] is system.run_shutdown_hooks

        # Simulate Python's LIFO atexit execution order and verify user hook runs first.
        for callback in reversed(list(atexit_stack)):
            callback()  # type: ignore[operator]
        assert events[0] == "user-hook"
        assert "provider.shutdown" in events
        assert events.index("user-hook") < events.index("provider.shutdown")
    finally:
        tracing_setup.shutdown()


def test_shutdown_runs_hooks_and_exits_cleanly(monkeypatch):
    from pypepper.common import tracing
    from pypepper.common.log import log

    events: list[str] = []
    monkeypatch.setattr(tracing, "shutdown", lambda: (_ for _ in ()).throw(RuntimeError("otel-fail")))
    monkeypatch.setattr(log, "close", lambda: events.append("log-closed"))
    system.on_shutdown(lambda: events.append("user-hook"))

    with pytest.raises(SystemExit) as exc_info:
        system.shutdown(exit_code=0)

    assert exc_info.value.code == 0
    assert system.is_shutting_down() is True
    assert events == ["user-hook", "log-closed"]


def test_shutdown_event_finite_timeout_wakes_promptly_after_contended_signal():
    import time

    evt = system.get_shutdown_event()
    waiter_started = threading.Event()
    waiter_done = threading.Event()

    def _waiter() -> None:
        waiter_started.set()
        if evt.wait(timeout=5.0):
            waiter_done.set()

    t = threading.Thread(target=_waiter)
    t.start()
    try:
        assert waiter_started.wait(timeout=1.0) is True
        time.sleep(0.02)
        with evt._state_lock:  # type: ignore[attr-defined]
            evt.set_from_signal()  # type: ignore[attr-defined]
            assert evt._missed_notify is True  # type: ignore[attr-defined]

        start = time.monotonic()
        assert waiter_done.wait(timeout=0.5) is True
        assert (time.monotonic() - start) < 0.5
    finally:
        t.join(timeout=1.0)


def test_reset_shutdown_state_handles_none_previous_handler(monkeypatch):
    system._previous_handlers[signal.SIGTERM] = None  # type: ignore[assignment]
    monkeypatch.setattr(signal, "signal", lambda *_args: (_ for _ in ()).throw(AssertionError("should skip None")))
    system.reset_shutdown_state()
    assert system._previous_handlers == {}


def test_signal_safe_event_wait_fast_path_when_already_set():
    evt = system._SignalSafeEvent()
    evt.set()
    assert evt.wait(timeout=1.0) is True


def test_handle_signals_idempotent_and_preserves_original_handler_on_external_override():
    def _custom_handler(*_args: object) -> None:
        return None

    orig_sigint = signal.getsignal(signal.SIGINT)
    try:
        system.handle_signals()
        # Second call sees handler already installed (prev is handler).
        system.handle_signals()
        assert system._previous_handlers[signal.SIGINT] == orig_sigint

        # External override followed by handle_signals must not clobber original handler.
        signal.signal(signal.SIGINT, _custom_handler)
        system.handle_signals()
        assert system._previous_handlers[signal.SIGINT] == orig_sigint
        assert signal.getsignal(signal.SIGINT) is system.handler
    finally:
        system.reset_shutdown_state()
        assert signal.getsignal(signal.SIGINT) == orig_sigint
