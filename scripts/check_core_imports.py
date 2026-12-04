#!/usr/bin/env python3
"""Verify pypepper's core modules import and run without any optional extras installed."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
from types import SimpleNamespace


def _assert_not_installed(pkg: str) -> None:
    if importlib.util.find_spec(pkg) is not None:
        raise AssertionError(f"Expected optional package {pkg!r} to be absent in core-only env")


def main() -> None:
    for optional_pkg in ("arrow", "fastapi", "uvicorn", "sqlalchemy", "mongoengine", "opentelemetry"):
        _assert_not_installed(optional_pkg)

    from pypepper.common import system
    from pypepper.common.config import config
    from pypepper.common.security.crypto.elliptic.algorithm import HashAlgorithmName
    from pypepper.common.security.crypto.elliptic.ecdsa import ecdsa
    from pypepper.common.tracing import get_tracer, is_tracing_available, setup_from_config
    from pypepper.common.utils import time as time_utils
    from pypepper.event import event
    from pypepper.fsm import fsm
    from pypepper.scheduler import Channel, Job, Status, Task, Worker, Workflow
    from pypepper.scheduler.executor import CallableExecutor
    from pypepper.scheduler.store import configure_job_store, reset_job_store

    assert is_tracing_available() is False
    assert "T" in time_utils.get_utc_datetime()
    assert "T" in time_utils.get_datetime("Asia/Shanghai")

    config.load_config("./conf/app.config.yaml")
    system.run_shutdown_hooks()
    system.reset_shutdown_state()

    # Signed event works out of the box because cryptography is in core dependencies.
    key = ecdsa.new_key_pair()
    evt = event.new(name="ping", src="init")
    evt.add_payload("p1", "cat", b"hello", HashAlgorithmName.SHA256)
    evt.sign(ecdsa.get_private_key_pem(key), HashAlgorithmName.SHA256)
    assert evt.verify(ecdsa.get_public_key_pem(key), HashAlgorithmName.SHA256) is True

    # FSM works out of the box.
    s0, s1 = fsm.State("init"), fsm.State("done")
    machine = fsm.new(fsm.Options("core", s0, [fsm.Transition(evt, [s0], s1)]))
    assert machine.on(evt).state.value == "done"

    # Scheduler + InMemoryJobStore + NoOp tracer work out of the box.
    reset_job_store()
    with get_tracer("core").start_as_current_span("smoke") as span:
        span.set_attribute("ok", True)

    wf = Workflow()
    wf.add_task(
        Task(
            channel_id="core-ch",
            dag_id="d",
            fingerprint="f",
            name="t",
            category="c",
            description="",
            tags=[],
            executor=CallableExecutor(lambda t, c: "ok"),
        )
    )
    job = Job(category="core", channel_id="core-ch")
    job.workflows = [wf]
    job.scheduled()
    chan = Channel()
    asyncio.run(chan.send(job))
    asyncio.run(Worker(chan).run_once())
    assert job.status == Status.COMPLETED.value

    # Missing extras raise clear ImportError instructions.
    try:
        setup_from_config(SimpleNamespace(tracing=SimpleNamespace(enabled=True, console=True, otlp=None)))
        raise AssertionError("Expected ImportError when enabling tracing without extra")
    except ImportError as exc:
        assert "pypepper[tracing]" in str(exc)

    try:
        setup_from_config(
            SimpleNamespace(tracing=SimpleNamespace(enabled=True, console=False, otlp=SimpleNamespace(enabled=True)))
        )
        raise AssertionError("Expected ImportError when enabling OTLP tracing without extra")
    except ImportError as exc:
        assert "pypepper[tracing]" in str(exc)

    for backend, extra in (("postgres", "sql"), ("mysql", "sql"), ("mongodb", "mongo")):
        try:
            configure_job_store(backend, uri="example://localhost/db")  # type: ignore[arg-type]
            raise AssertionError(f"Expected ImportError for {backend} store without {extra} extra")
        except ImportError as exc:
            assert f"pypepper[{extra}]" in str(exc)

    lazy_cases = [
        ("pypepper.network", "server", "http"),
        ("pypepper.network.http.sse", "SSEEvent", "http"),
        ("pypepper.helper.db", "mysql", "sql"),
        ("pypepper.helper.db", "mongodb", "mongo"),
        ("pypepper.common.tracing", "TracingMiddleware", "http,tracing"),
    ]
    for mod_name, attr_name, extra in lazy_cases:
        mod = importlib.import_module(mod_name)
        try:
            getattr(mod, attr_name)
            raise AssertionError(f"Expected ImportError for {mod_name}.{attr_name}")
        except ImportError as exc:
            assert f"pypepper[{extra}]" in str(exc)

    print("Core-only import & runtime verification passed.")


if __name__ == "__main__":
    main()
