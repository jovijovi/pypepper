import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from unittest.mock import patch

import pytest

from pypepper.scheduler.executor import CallableExecutor, Executor
from pypepper.scheduler.task import Task
from pypepper.scheduler.workflow import Workflow


def _hold_until(release: threading.Event, started: threading.Event) -> None:
    started.set()
    assert release.wait(timeout=60)


def _release_after(started: threading.Event, release: threading.Event, delay: float = 1.5) -> None:
    def _go() -> None:
        started.wait(timeout=60)
        time.sleep(delay)
        release.set()

    threading.Thread(target=_go, daemon=True).start()


def _task(name: str, executor, **kwargs) -> Task:
    return Task(
        channel_id="c",
        dag_id="d",
        fingerprint=f"fp-{name}",
        name=name,
        category="c",
        description="",
        tags=[],
        executor=executor,
        **kwargs,
    )


def test_workflow_runs_executors_in_order():
    executed = []

    def make_exec(name):
        def _run(task, context):
            executed.append(name)
            return name

        return CallableExecutor(_run)

    task_1 = Task(
        channel_id="channel_1",
        dag_id="dag_1",
        fingerprint="fingerprint_1",
        name="Test Task",
        category="Test Category",
        description="This is a test task",
        tags=[],
        executor=make_exec("t1"),
    )

    task_2 = Task(
        channel_id="channel_2",
        dag_id="dag_2",
        fingerprint="fingerprint_2",
        name="Another Test Task",
        category="Another Test Category",
        description="This is another test task",
        tags=[],
        executor=make_exec("t2"),
    )

    workflow = Workflow()
    assert workflow.run() == []

    workflow.add_task(task_1)
    workflow.add_tasks([task_2])
    tasks = workflow.get_tasks()

    assert len(tasks) == 2
    assert tasks[0] == task_1
    assert tasks[1] == task_2

    results = workflow.run()
    assert results == ["t1", "t2"]
    assert executed == ["t1", "t2"]


def test_workflow_optional_task_failure_continues():
    def boom(task, context):
        raise RuntimeError("boom")

    def ok(task, context):
        return "ok"

    failing = _task("fail", CallableExecutor(boom), optional=True)
    succeeding = _task("ok", CallableExecutor(ok))

    workflow = Workflow()
    workflow.add_tasks([failing, succeeding])
    assert workflow.run() == [None, "ok"]


def test_workflow_non_optional_failure_raises():
    def boom(task, context):
        raise RuntimeError("boom")

    task = _task("fail", CallableExecutor(boom), optional=False)
    workflow = Workflow()
    workflow.add_task(task)
    with pytest.raises(RuntimeError, match="boom"):
        workflow.run()


def test_noop_executor():
    task = _task("noop", Executor())
    workflow = Workflow()
    workflow.add_task(task)
    assert workflow.run() == [None]


def test_workflow_round_times_succeeds_on_later_round():
    calls = {"n": 0}

    def flaky(task, context):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError(f"fail-{calls['n']}")
        return "ok"

    task = _task("rounds", CallableExecutor(flaky), round_times=3, retry_count=0)
    workflow = Workflow()
    workflow.add_task(task)
    assert workflow.run() == ["ok"]
    assert calls["n"] == 3


def test_workflow_round_timeout_counts_as_failure_then_retry():
    calls = {"n": 0}
    started = threading.Event()
    release = threading.Event()

    def slow_then_fast(task, context):
        calls["n"] += 1
        if calls["n"] == 1:
            _hold_until(release, started)
            return "late"
        return "ok"

    task = _task(
        "timeout",
        CallableExecutor(slow_then_fast),
        round_timeout=1,
        retry_count=1,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    _release_after(started, release)
    assert workflow.run() == ["ok"]
    assert calls["n"] == 2


def test_workflow_retry_until_completed_with_zero_count():
    calls = {"n": 0}

    def eventually(task, context):
        calls["n"] += 1
        if calls["n"] < 4:
            raise RuntimeError("not yet")
        return "done"

    task = _task(
        "until",
        CallableExecutor(eventually),
        retry_until_completed=True,
        retry_count=0,
        retry_until_max=10,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    assert workflow.run() == ["done"]
    assert calls["n"] == 4


def test_workflow_retry_until_with_count_caps_attempts():
    calls = {"n": 0}

    def always_fail(task, context):
        calls["n"] += 1
        raise RuntimeError("nope")

    task = _task(
        "until-cap",
        CallableExecutor(always_fail),
        retry_until_completed=True,
        retry_count=2,
        retry_until_max=100,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    with pytest.raises(RuntimeError, match="nope"):
        workflow.run()
    assert calls["n"] == 3


def test_workflow_retry_until_max_exhausted():
    calls = {"n": 0}

    def always_fail(task, context):
        calls["n"] += 1
        raise RuntimeError("nope")

    task = _task(
        "until-max",
        CallableExecutor(always_fail),
        retry_until_completed=True,
        retry_count=0,
        retry_until_max=5,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    with pytest.raises(RuntimeError, match="nope"):
        workflow.run()
    assert calls["n"] == 5


def test_task_rejects_invalid_retry_until_max():
    with pytest.raises(ValueError, match="retry_until_max"):
        _task("bad", Executor(), retry_until_max=0)


def test_task_rejects_invalid_round_times():
    with pytest.raises(ValueError, match="round_times"):
        _task("bad", Executor(), round_times=0)


def test_task_rejects_negative_round_timeout():
    with pytest.raises(ValueError, match="round_timeout"):
        _task("bad", Executor(), round_timeout=-1)


def test_task_rejects_negative_retry_delay():
    with pytest.raises(ValueError, match="retry_delay"):
        _task("bad", Executor(), retry_delay=-1)


def test_task_rejects_negative_retry_count():
    with pytest.raises(ValueError, match="retry_count"):
        _task("bad", Executor(), retry_count=-1)


def test_workflow_classic_retry_count_and_delay(monkeypatch):
    calls = {"n": 0}
    delays: list[float] = []

    def flaky(task, context):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError(f"fail-{calls['n']}")
        return "ok"

    def track_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr(time, "sleep", track_sleep)

    task = _task(
        "classic",
        CallableExecutor(flaky),
        retry_count=2,
        retry_delay=7,
        retry_until_completed=False,
    )
    workflow = Workflow()
    workflow.add_task(task)
    assert workflow.run() == ["ok"]
    assert calls["n"] == 3
    assert delays == [7, 7]


def test_workflow_classic_retry_exhausted():
    calls = {"n": 0}

    def always_fail(task, context):
        calls["n"] += 1
        raise RuntimeError("nope")

    task = _task(
        "classic-exhausted",
        CallableExecutor(always_fail),
        retry_count=2,
        retry_delay=0,
        retry_until_completed=False,
    )
    workflow = Workflow()
    workflow.add_task(task)
    with pytest.raises(RuntimeError, match="nope"):
        workflow.run()
    assert calls["n"] == 3


def test_workflow_round_times_resets_retry_budget():
    calls = {"n": 0}

    def fail_then_ok(task, context):
        calls["n"] += 1
        # Round 1: fail both attempts; round 2 first attempt succeeds.
        if calls["n"] < 3:
            raise RuntimeError(f"fail-{calls['n']}")
        return "ok"

    task = _task(
        "budget-reset",
        CallableExecutor(fail_then_ok),
        round_times=2,
        retry_count=1,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    assert workflow.run() == ["ok"]
    assert calls["n"] == 3


def test_workflow_all_rounds_exhausted():
    calls = {"n": 0}

    def always_fail(task, context):
        calls["n"] += 1
        raise RuntimeError("nope")

    task = _task(
        "rounds-exhausted",
        CallableExecutor(always_fail),
        round_times=2,
        retry_count=1,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    with pytest.raises(RuntimeError, match="nope"):
        workflow.run()
    assert calls["n"] == 4  # 2 rounds × (1+1) attempts


def test_workflow_round_timeout_joins_started_execute_before_return():
    """Hung execute still raises TimeoutError, but only after the pool thread finishes."""
    started = threading.Event()
    release = threading.Event()
    exited = threading.Event()

    def hang(task, context):
        _hold_until(release, started)
        exited.set()
        return "never"

    task = _task(
        "hang",
        CallableExecutor(hang),
        round_timeout=1,
        retry_count=0,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    _release_after(started, release)
    t0 = time.monotonic()
    try:
        with pytest.raises(TimeoutError, match="execute still running"):
            workflow.run()
        elapsed = time.monotonic() - t0
        assert elapsed >= 0.9
        assert exited.is_set()
    finally:
        release.set()


def test_workflow_round_timeout_started_failure_is_logged_after_join():
    """Started execute that fails after wait-timeout is joined, then logged."""
    started = threading.Event()
    release = threading.Event()

    def hang_then_fail(task, context):
        _hold_until(release, started)
        raise RuntimeError("join-fail")

    warnings: list[str] = []

    def capture_warn(msg, *args, **kwargs):
        warnings.append(str(msg))

    task = _task(
        "join-fail",
        CallableExecutor(hang_then_fail),
        round_timeout=1,
        retry_count=0,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    _release_after(started, release)
    try:
        with (
            patch("pypepper.scheduler.workflow.log.warn", side_effect=capture_warn),
            pytest.raises(TimeoutError, match="execute still running"),
        ):
            workflow.run()
        assert any("join-fail" in msg for msg in warnings)
    finally:
        release.set()


def test_workflow_round_timeout_retry_does_not_overlap_started_execute():
    concurrent = {"n": 0}
    max_concurrent = {"n": 0}
    lock = threading.Lock()
    calls = {"n": 0}
    started = threading.Event()
    release = threading.Event()

    def work(task, context):
        calls["n"] += 1
        with lock:
            concurrent["n"] += 1
            max_concurrent["n"] = max(max_concurrent["n"], concurrent["n"])
        try:
            if calls["n"] == 1:
                _hold_until(release, started)
                return "late"
            return "ok"
        finally:
            with lock:
                concurrent["n"] -= 1

    task = _task(
        "no-overlap",
        CallableExecutor(work),
        round_timeout=1,
        retry_count=1,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    _release_after(started, release)
    assert workflow.run() == ["ok"]
    assert calls["n"] == 2
    assert max_concurrent["n"] == 1


def test_workflow_soft_timeout_returns_result_when_future_finishes_in_race():
    """If wait times out but the future completed successfully, return the result."""

    class _RacePool:
        def submit(self, fn, *args, **kwargs):
            future = Future()
            future.set_result("ok")
            return future

    real_result = Future.result

    def result_raise_timeout_once(self, timeout=None):
        if timeout is not None:
            raise FuturesTimeoutError()
        return real_result(self, timeout=timeout)

    with (
        patch("pypepper.scheduler.workflow._soft_timeout_pool", return_value=_RacePool()),
        patch.object(Future, "result", result_raise_timeout_once),
    ):
        task = _task("race", CallableExecutor(lambda t, c: "unused"), round_timeout=1)
        workflow = Workflow()
        workflow.add_task(task)
        assert workflow.run() == ["ok"]


def test_soft_timeout_pool_is_reused():
    from pypepper.scheduler import workflow as wf

    pool = wf._soft_timeout_pool()
    assert pool is wf._soft_timeout_pool()
    assert pool._max_workers == wf._SOFT_TIMEOUT_MAX_WORKERS


def test_workflow_soft_timeout_cancels_queued_before_start():
    """Under a saturated pool, pre-start timeout cancels queued work (no late execute)."""
    release = threading.Event()
    occupied = threading.Event()
    entered_second = threading.Event()
    calls = {"second": 0}

    def occupy(task, context):
        occupied.set()
        release.wait(timeout=60)
        return "occupy-done"

    def second(task, context):
        calls["second"] += 1
        entered_second.set()
        return "second-done"

    tiny = ThreadPoolExecutor(max_workers=1)
    try:
        with patch("pypepper.scheduler.workflow._soft_timeout_pool", return_value=tiny):
            hang_task = _task("occupy", CallableExecutor(occupy), round_timeout=30, retry_count=0)
            hang_future = tiny.submit(hang_task.executor.execute, hang_task, hang_task.context)
            assert occupied.wait(timeout=2), "occupy never grabbed the pool thread"

            task = _task(
                "queued",
                CallableExecutor(second),
                round_timeout=1,
                retry_count=0,
                retry_delay=0,
            )
            workflow = Workflow()
            workflow.add_task(task)
            with pytest.raises(TimeoutError, match="timed out before start"):
                workflow.run()
            assert calls["second"] == 0
            assert not entered_second.is_set()
        release.set()
        hang_future.result(timeout=5)
        assert calls["second"] == 0
        assert not entered_second.is_set()
    finally:
        release.set()
        tiny.shutdown(wait=False, cancel_futures=True)


def test_workflow_without_round_timeout_does_not_use_pool():
    calls = {"execute": 0}

    class _CountingExecutor(Executor):
        def execute(self, task, context=None):
            calls["execute"] += 1
            return "sync"

    with patch("pypepper.scheduler.workflow._soft_timeout_pool") as pool_factory:
        task = _task("no-timeout", _CountingExecutor(), round_timeout=0)
        workflow = Workflow()
        workflow.add_task(task)
        assert workflow.run() == ["sync"]
        pool_factory.assert_not_called()
    assert calls["execute"] == 1


def test_workflow_executor_timeout_error_not_wrapped_as_round_timeout():
    def boom_timeout(task, context):
        raise TimeoutError("executor-own-timeout")

    task = _task(
        "exec-timeout",
        CallableExecutor(boom_timeout),
        round_timeout=5,
        retry_count=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    with pytest.raises(TimeoutError, match="executor-own-timeout"):
        workflow.run()


def test_workflow_retry_until_max_is_per_round_not_global():
    calls = {"n": 0}

    def fail_until_round2(task, context):
        calls["n"] += 1
        # Round 1: 2 failures; round 2 first succeeds → proves budget resets.
        if calls["n"] < 3:
            raise RuntimeError(f"fail-{calls['n']}")
        return "ok"

    task = _task(
        "until-per-round",
        CallableExecutor(fail_until_round2),
        round_times=2,
        retry_until_completed=True,
        retry_count=0,
        retry_until_max=2,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    assert workflow.run() == ["ok"]
    assert calls["n"] == 3


def test_workflow_bounded_join_skips_overlapping_submit():
    started = threading.Event()
    release = threading.Event()
    calls = {"n": 0}

    def hang(task, context):
        calls["n"] += 1
        _hold_until(release, started)
        return "done"

    task = _task(
        "bounded-join",
        CallableExecutor(hang),
        round_timeout=1,
        round_timeout_join=1,
        retry_count=1,
        retry_delay=0,
    )
    workflow = Workflow()
    workflow.add_task(task)
    try:
        with pytest.raises(TimeoutError, match="execute still running"):
            workflow.run()
        assert calls["n"] == 1
    finally:
        release.set()


def test_execute_once_pops_completed_inflight_future():
    from concurrent.futures import Future as ConcurrentFuture

    from pypepper.scheduler import workflow as wf

    done: ConcurrentFuture[object | None] = ConcurrentFuture()
    done.set_result("stale")
    task = _task("pop-done", CallableExecutor(lambda t, c: "ok"), round_timeout=1)
    wf._inflight[task.id] = done
    try:
        assert Workflow._execute_once(task) == "ok"
        assert wf._inflight.get(task.id) is not done
    finally:
        wf._inflight.pop(task.id, None)


def test_inflight_cleaned_automatically_after_late_finish():
    from threading import Event as ThreadEvent

    from pypepper.scheduler import workflow as wf

    started = ThreadEvent()
    release = ThreadEvent()
    finished = ThreadEvent()

    def _slow(task, context):
        started.set()
        release.wait(timeout=5)
        finished.set()
        return "late"

    task = _task("late-clean", CallableExecutor(_slow), round_timeout=1, round_timeout_join=1)
    workflow = Workflow()
    workflow.add_task(task)
    try:
        with pytest.raises(TimeoutError, match="execute still running"):
            workflow.run()
        assert started.is_set()
        assert task.id in wf._inflight
    finally:
        release.set()

    assert finished.wait(timeout=5)
    # Give done_callback a moment to pop the entry.
    import time as time_mod

    deadline = time_mod.monotonic() + 2.0
    while task.id in wf._inflight and time_mod.monotonic() < deadline:
        time_mod.sleep(0.01)
    assert task.id not in wf._inflight


def test_workflow_retry_delay_exits_early_on_cancel():
    import threading
    import time as time_mod

    from pypepper.scheduler.base import CANCEL_EVENT_KEY

    attempts = {"n": 0}

    def _fail(task, context):
        attempts["n"] += 1
        raise RuntimeError("transient")

    cancel_evt = threading.Event()
    task = _task("cancel-retry", CallableExecutor(_fail), retry_count=5, retry_delay=30)
    task.context.with_value(CANCEL_EVENT_KEY, cancel_evt)

    workflow = Workflow()
    workflow.add_task(task)

    timer = threading.Timer(0.05, cancel_evt.set)
    timer.start()
    start = time_mod.monotonic()
    try:
        result = workflow.run()
    finally:
        timer.cancel()
    elapsed = time_mod.monotonic() - start
    assert elapsed < 1.0
    assert attempts["n"] == 1
    assert result == [None]


def test_workflow_skips_task_when_already_cancelled():
    import threading

    from pypepper.scheduler.base import CANCEL_EVENT_KEY

    ran = []
    cancel_evt = threading.Event()
    cancel_evt.set()
    task = _task("pre-cancelled", CallableExecutor(lambda t, c: ran.append(1)))
    task.context.with_value(CANCEL_EVENT_KEY, cancel_evt)

    wf_inst = Workflow()
    wf_inst.add_task(task)
    assert wf_inst.run() == [None]
    assert ran == []


def test_soft_timeout_pool_uses_daemon_threads_and_shutdown_clears_ref():
    from pypepper.scheduler import shutdown_soft_timeout_pool
    from pypepper.scheduler import workflow as wf

    assert shutdown_soft_timeout_pool is wf.shutdown_soft_timeout_pool
    wf.shutdown_soft_timeout_pool()
    pool = wf._soft_timeout_pool()
    try:
        fut = pool.submit(lambda: threading.current_thread().daemon)
        assert fut.result(timeout=5) is True
        assert pool._daemon_threads and all(t.daemon for t in pool._daemon_threads)
    finally:
        wf.shutdown_soft_timeout_pool()

    with pytest.raises(RuntimeError, match="shutdown"):
        pool.submit(lambda: None)

    assert wf._soft_timeout_pool_ref is None
    recreated = wf._soft_timeout_pool()
    assert recreated is not pool
    wf.shutdown_soft_timeout_pool()


def test_execute_once_atomic_inflight_reservation_blocks_concurrent_submit(monkeypatch):
    from pypepper.scheduler import workflow as wf

    submit_entered = threading.Event()
    submit_release = threading.Event()
    submit_calls = {"n": 0}
    real_pool = ThreadPoolExecutor(max_workers=2)

    class _GatedPool:
        def submit(self, fn, *args, **kwargs):
            submit_calls["n"] += 1
            submit_entered.set()
            assert submit_release.wait(timeout=5.0)
            return real_pool.submit(fn, *args, **kwargs)

    monkeypatch.setattr(wf, "_soft_timeout_pool", lambda: _GatedPool())

    task = _task("atomic-reserve", CallableExecutor(lambda t, c: "ok"), round_timeout=2)
    t1_res: list[object] = []
    t1 = threading.Thread(target=lambda: t1_res.append(Workflow._execute_once(task)), daemon=True)
    t1.start()
    try:
        assert submit_entered.wait(timeout=2.0)
        # Concurrent caller for the same task.id sees reservation placeholder and fails fast.
        with pytest.raises(TimeoutError, match="execute still running"):
            Workflow._execute_once(task)
        assert submit_calls["n"] == 1
    finally:
        submit_release.set()
        t1.join(timeout=2.0)
        real_pool.shutdown(wait=True)

    assert not t1.is_alive()
    assert t1_res == ["ok"]
    assert task.id not in wf._inflight


def test_execute_once_cleans_placeholder_when_pool_submit_raises(monkeypatch):
    from pypepper.scheduler import workflow as wf

    class _BoomPool:
        def submit(self, fn, *args, **kwargs):
            raise RuntimeError("pool down")

    monkeypatch.setattr(wf, "_soft_timeout_pool", lambda: _BoomPool())
    task = _task("reserve-err", CallableExecutor(lambda t, c: "ok"), round_timeout=1)

    with pytest.raises(RuntimeError, match="pool down"):
        Workflow._execute_once(task)
    assert task.id not in wf._inflight
