import os
import signal

import pytest

from pypepper.common import system


def test_handle_signals_registers_handlers():
    system.handle_signals()
    assert signal.getsignal(signal.SIGINT) is system.handler
    assert signal.getsignal(signal.SIGTERM) is system.handler


def test_handler_first_signal_sets_flag_and_raises_system_exit_zero():
    assert system.is_shutting_down() is False
    assert system._last_signal is None

    with pytest.raises(SystemExit) as exc_info:
        system.handler(signal.SIGTERM, None)

    assert exc_info.value.code == 0
    assert system.is_shutting_down() is True
    assert system.get_shutdown_event().is_set() is True
    assert system._last_signal == signal.SIGTERM


def test_handler_second_signal_forces_immediate_exit(monkeypatch):
    exited: list[int] = []
    monkeypatch.setattr(os, "_exit", lambda code: exited.append(code))

    with pytest.raises(SystemExit):
        system.handler(signal.SIGINT, None)

    system.handler(signal.SIGINT, None)
    assert exited == [128 + signal.SIGINT]


def test_on_shutdown_rejects_non_callable():
    with pytest.raises(ValueError, match="callable"):
        system.on_shutdown("not-callable")  # type: ignore[arg-type]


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
