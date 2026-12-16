import asyncio
import threading

import pytest

from pypepper.scheduler import events
from pypepper.scheduler.channel import Channel
from pypepper.scheduler.executor import CallableExecutor
from pypepper.scheduler.job import Job
from pypepper.scheduler.status import Status
from pypepper.scheduler.task import Task
from pypepper.scheduler.worker import Worker
from pypepper.scheduler.workflow import Workflow


@pytest.mark.asyncio
async def test_worker_processes_job_workflows():
    executed = []

    def work(task, context):
        executed.append(task.name)
        return task.name

    workflow = Workflow()
    workflow.add_task(
        Task(
            channel_id="ch",
            dag_id="dag",
            fingerprint="fp",
            name="step1",
            category="c",
            description="",
            tags=[],
            executor=CallableExecutor(work),
        )
    )

    job = Job(category="test", channel_id="worker-test")
    job.workflows = [workflow]
    # Mimic dispatch lifecycle before enqueue
    assert job._fsm.on(events.INIT).error is None
    assert job._fsm.on(events.SCHEDULE).error is None

    chan = Channel()
    await chan.send(job)

    worker = Worker(chan)
    processed = await worker.run_once()

    assert processed is job
    assert executed == ["step1"]
    assert job._fsm.current().value == Status.COMPLETED


def _make_job(channel_id: str, name: str, work) -> Job:
    workflow = Workflow()
    workflow.add_task(
        Task(
            channel_id="ch",
            dag_id="dag",
            fingerprint=f"fp-{name}",
            name=name,
            category="c",
            description="",
            tags=[],
            executor=CallableExecutor(work),
        )
    )
    job = Job(category="test", channel_id=channel_id)
    job.workflows = [workflow]
    assert job._fsm.on(events.INIT).error is None
    assert job._fsm.on(events.SCHEDULE).error is None
    return job


async def _wait_until_set(evt: threading.Event, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not evt.is_set() and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    assert evt.is_set()


@pytest.mark.asyncio
async def test_run_forever_continues_after_job_failure():
    executed = []
    good_done = asyncio.Event()

    def fail(task, context):
        raise RuntimeError("boom")

    def ok(task, context):
        executed.append(task.name)
        good_done.set()
        return task.name

    chan = Channel()
    await chan.send(_make_job("forever-fail", "bad", fail))
    await chan.send(_make_job("forever-fail", "good", ok))

    worker = Worker(chan)
    forever = asyncio.create_task(worker.run_forever())
    await asyncio.wait_for(good_done.wait(), timeout=5.0)
    assert executed == ["good"]
    chan.request_stop()
    await asyncio.wait_for(forever, timeout=2.0)


@pytest.mark.asyncio
async def test_request_stop_unblocks_empty_receive(monkeypatch):
    """Prove Event wake: receive must enter _stopped.wait before stop."""
    entered_wait = asyncio.Event()
    real_wait = asyncio.Event.wait
    chan = Channel()

    async def wait_marking(self, *args, **kwargs):
        if self is chan._stopped:
            entered_wait.set()
        return await real_wait(self, *args, **kwargs)

    monkeypatch.setattr(asyncio.Event, "wait", wait_marking)
    recv = asyncio.create_task(chan.receive())
    await asyncio.wait_for(entered_wait.wait(), timeout=2.0)
    assert not recv.done()
    chan.request_stop()
    assert await asyncio.wait_for(recv, timeout=2.0) is None
    assert chan.stop is True


@pytest.mark.asyncio
async def test_request_stop_does_not_steal_bounded_capacity():
    """Regression: stop must not fill the only free slot on a bounded channel."""
    chan = Channel(maxsize=1)
    assert await chan.send("occupier") == "ok"
    assert await chan.receive() == "occupier"
    assert chan.length() == 0
    chan.request_stop()
    assert chan.length() == 0
    # send refuses because stopped (not because queue full)
    assert await chan.send("after-stop") == "stopped"
    assert chan.length() == 0


@pytest.mark.asyncio
async def test_request_stop_drains_queued_jobs():
    executed = []

    def work(task, context):
        executed.append(task.name)
        return task.name

    job = _make_job("drain", "left-behind", work)
    chan = Channel()
    await chan.send(job)
    chan.request_stop()
    worker = Worker(chan)
    processed = await worker.run_once()
    assert processed is job
    assert executed == ["left-behind"]
    assert job._fsm.current().value == Status.COMPLETED
    assert await worker.run_once() is None
    assert chan.length() == 0


@pytest.mark.asyncio
async def test_direct_receive_drains_after_stop_when_queued():
    """When stop is already set, receive() deterministically drains via get_nowait."""
    chan = Channel()
    await chan.send("queued")
    chan.request_stop()
    assert await chan.receive() == "queued"
    assert chan.length() == 0
    assert await chan.receive() is None


@pytest.mark.asyncio
async def test_run_forever_drains_queued_jobs_after_stop():
    executed = []

    def work(task, context):
        executed.append(task.name)
        return task.name

    chan = Channel()
    await chan.send(_make_job("drain-forever", "first", work))
    await chan.send(_make_job("drain-forever", "second", work))
    chan.request_stop()
    await Worker(chan).run_forever()
    assert executed == ["first", "second"]
    assert chan.length() == 0


@pytest.mark.asyncio
async def test_concurrent_send_and_request_stop_are_atomic():
    """Successful enqueue and stop-reject are mutually exclusive."""
    for _ in range(50):
        chan = Channel()
        result = {"send_ok": False}

        async def sender(target: Channel = chan, state: dict[str, bool] = result) -> None:
            state["send_ok"] = await target.send("item") == "ok"

        async def stopper(target: Channel = chan) -> None:
            target.request_stop()

        await asyncio.gather(sender(), stopper())
        if result["send_ok"]:
            assert chan.length() == 1
            assert await chan.receive() == "item"
            assert chan.length() == 0
        else:
            assert chan.stop is True
            assert chan.length() == 0
            assert await chan.receive() is None


def test_thread_send_and_request_stop_are_atomic():
    """Lock must serialize send vs stop across threads (Job.scheduled vs Worker)."""
    for _ in range(50):
        chan = Channel()
        barrier = threading.Barrier(2)
        send_ok = {"v": False}

        def sender(
            target: Channel = chan,
            sync_barrier: threading.Barrier = barrier,
            state: dict[str, bool] = send_ok,
        ) -> None:
            sync_barrier.wait(timeout=5)
            state["v"] = asyncio.run(target.send("item")) == "ok"

        def stopper(target: Channel = chan, sync_barrier: threading.Barrier = barrier) -> None:
            sync_barrier.wait(timeout=5)
            target.request_stop()

        t_send = threading.Thread(target=sender)
        t_stop = threading.Thread(target=stopper)
        t_send.start()
        t_stop.start()
        t_send.join(timeout=5)
        t_stop.join(timeout=5)
        assert not t_send.is_alive() and not t_stop.is_alive()
        if send_ok["v"]:
            assert chan.length() == 1
            assert asyncio.run(chan.receive()) == "item"
            assert chan.length() == 0
        else:
            assert chan.stop is True
            assert chan.length() == 0
            assert asyncio.run(chan.receive()) is None


@pytest.mark.asyncio
async def test_live_wait_stop_drains_queued_item_when_get_is_pending():
    """If stop wins the live wait, a ready queue item is still drained (get_nowait)."""
    chan = Channel()
    await chan.send("queued")
    started = asyncio.Event()

    async def hanging_get() -> object:
        started.set()
        await asyncio.sleep(3600)
        raise AssertionError("queue.get should have been cancelled")

    chan._queue.get = hanging_get  # type: ignore[method-assign]
    recv = asyncio.create_task(chan.receive())
    await asyncio.wait_for(started.wait(), timeout=2.0)
    chan.request_stop()
    assert await asyncio.wait_for(recv, timeout=2.0) == "queued"
    assert chan.length() == 0


@pytest.mark.asyncio
async def test_stop_property_is_read_only():
    chan = Channel()
    with pytest.raises(AttributeError):
        chan.stop = True  # type: ignore[misc]
    chan.request_stop()
    assert chan.stop is True


def test_request_stop_is_idempotent():
    chan = Channel()
    chan.request_stop()
    chan.request_stop()
    assert chan.stop is True


def test_scheduled_raises_channel_stopped_error_and_rolls_back():
    from pypepper.scheduler.channel import manager
    from pypepper.scheduler.job import ChannelEnqueueError, ChannelFullError, ChannelStoppedError, Job

    assert not issubclass(ChannelStoppedError, ChannelFullError)
    assert issubclass(ChannelStoppedError, ChannelEnqueueError)
    assert issubclass(ChannelFullError, ChannelEnqueueError)

    chan = Channel()
    chan.request_stop()
    channel_id = "stopped-enqueue"
    manager.put(channel_id, chan)
    try:
        job = Job(category="x", channel_id=channel_id)
        with pytest.raises(ChannelStoppedError, match="channel stopped"):
            job.scheduled()
        assert job._fsm.current().value == Status.UNKNOWN
        assert job.status == Status.UNKNOWN.value
        assert Job.get_saved(job.id) is None

        job2 = Job(category="x", channel_id=channel_id)
        with pytest.raises(ChannelEnqueueError, match="channel stopped"):
            job2.scheduled()
        assert job2._fsm.current().value == Status.UNKNOWN
        assert Job.get_saved(job2.id) is None
    finally:
        manager.remove(channel_id)


@pytest.mark.asyncio
async def test_run_forever_reenqueues_then_raises_job_requeued(monkeypatch):
    """RUN+FAIL persist fail → restore + re-enqueue + JobRequeuedError; later run_once completes."""
    from pypepper.scheduler.job import JobRequeuedError

    executed = []
    save_calls = {"n": 0}

    def work(task, context):
        executed.append(task.name)
        return task.name

    chan = Channel()
    job = _make_job("reenqueue", "retry-me", work)
    job.save()
    await chan.send(job)

    original_save = Job.save

    def flaky_save(self):
        save_calls["n"] += 1
        # First save is RUN; second is FAIL preferred path — both fail once, then succeed.
        if save_calls["n"] <= 2:
            raise RuntimeError(f"persist-fail-{save_calls['n']}")
        return original_save(self)

    monkeypatch.setattr(Job, "save", flaky_save)

    worker = Worker(chan)
    with pytest.raises(JobRequeuedError, match="re-enqueued"):
        await worker.run_forever()
    assert chan.length() == 1
    assert job._fsm.current().value == Status.SCHEDULED
    assert save_calls["n"] == 2

    processed = await worker.run_once()
    assert processed is job
    assert executed == ["retry-me"]
    assert job._fsm.current().value == Status.COMPLETED
    assert save_calls["n"] > 2


@pytest.mark.asyncio
async def test_run_forever_raises_job_redelivery_when_channel_actually_full(monkeypatch):
    """Fill the bounded slot after dequeue/restore so real QueueFull drives redelivery."""
    from pypepper.scheduler.job import JobRedeliveryError

    chan = Channel(maxsize=1)
    job = _make_job("orphan", "stuck", lambda t, c: None)
    job.save()
    await chan.send(job)

    original_save = Job.save
    saves = {"n": 0}
    original_restore = Job.restore_lifecycle

    def flaky_save(self):
        saves["n"] += 1
        if saves["n"] <= 2:
            raise RuntimeError("persist-fail")
        return original_save(self)

    def restore_and_fill(self, state, status):
        original_restore(self, state, status)
        # Slot free after dequeue — occupy it so re-enqueue hits QueueFull.
        chan._queue.put_nowait("filler")

    monkeypatch.setattr(Job, "save", flaky_save)
    monkeypatch.setattr(Job, "restore_lifecycle", restore_and_fill)

    worker = Worker(chan)
    with pytest.raises(JobRedeliveryError, match="channel full") as ei:
        await worker.run_forever()
    assert ei.value.reason == "full"
    assert ei.value.job is job
    assert chan.length() == 1  # filler only
    assert job._fsm.current().value == Status.FAILED
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.FAILED.value


@pytest.mark.asyncio
async def test_run_forever_raises_job_redelivery_when_channel_actually_stopped(monkeypatch):
    """request_stop during restore so real send returns stopped."""
    from pypepper.scheduler.job import JobRedeliveryError

    chan = Channel()
    job = _make_job("orphan-stop", "stuck", lambda t, c: None)
    job.save()
    await chan.send(job)

    original_save = Job.save
    saves = {"n": 0}
    original_restore = Job.restore_lifecycle

    def flaky_save(self):
        saves["n"] += 1
        if saves["n"] <= 2:
            raise RuntimeError("persist-fail")
        return original_save(self)

    def restore_and_stop(self, state, status):
        original_restore(self, state, status)
        chan.request_stop()

    monkeypatch.setattr(Job, "save", flaky_save)
    monkeypatch.setattr(Job, "restore_lifecycle", restore_and_stop)

    worker = Worker(chan)
    with pytest.raises(JobRedeliveryError, match="channel stopped") as ei:
        await asyncio.wait_for(worker.run_forever(), timeout=2.0)
    assert ei.value.reason == "stopped"
    assert ei.value.job is job
    assert chan.length() == 0
    assert job._fsm.current().value == Status.FAILED
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.FAILED.value


@pytest.mark.asyncio
async def test_run_forever_drains_after_stopped_redelivery(monkeypatch):
    """Stopped redelivery must not abort drain: leftovers still run, then the error is re-raised."""
    from pypepper.scheduler.job import JobRedeliveryError

    executed: list[str] = []

    def work(task, context):
        executed.append(task.name)
        return task.name

    chan = Channel()
    job_fail = _make_job("drain-redeliver", "lost", work)
    job_ok = _make_job("drain-redeliver", "kept", work)
    await chan.send(job_fail)
    await chan.send(job_ok)
    chan.request_stop()

    original_save = Job.save
    fail_id = job_fail.id

    def flaky_save(self):
        if self.id == fail_id and self._current_status() in (
            Status.IN_PROGRESS.value,
            Status.FAILED.value,
        ):
            raise RuntimeError("persist-fail")
        return original_save(self)

    monkeypatch.setattr(Job, "save", flaky_save)

    with pytest.raises(JobRedeliveryError, match="channel stopped") as ei:
        await asyncio.wait_for(Worker(chan).run_forever(), timeout=2.0)
    assert ei.value.reason == "stopped"
    assert ei.value.job is job_fail
    assert executed == ["kept"]
    assert job_fail._fsm.current().value == Status.FAILED
    assert job_ok._fsm.current().value == Status.COMPLETED
    assert chan.length() == 0


@pytest.mark.asyncio
async def test_worker_process_external_cancelled_error_cancels_cooperative_workflow():
    from pypepper.scheduler.base import CANCEL_EVENT_KEY

    started = threading.Event()
    saw_cancel = threading.Event()
    wf_done = threading.Event()

    def work(task, context):
        try:
            started.set()
            cancel_evt = context.context.get(CANCEL_EVENT_KEY)
            assert isinstance(cancel_evt, threading.Event)
            if cancel_evt.wait(timeout=5.0):
                saw_cancel.set()
        finally:
            wf_done.set()

    job = _make_job("cancel-coop", "wait-cancel", work)
    assert job.save() is True
    chan = Channel()
    assert await chan.send(job) == "ok"

    run_task = asyncio.create_task(Worker(chan).run_once())
    await _wait_until_set(started)

    run_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run_task, timeout=2.0)

    assert wf_done.is_set() is True
    assert saw_cancel.is_set() is True
    assert job.status == Status.CANCELLED.value
    durable = Job.get_saved(job.id)
    assert durable is not None
    assert durable.status == Status.CANCELLED.value


@pytest.mark.asyncio
async def test_worker_process_external_cancel_bounded_for_uncooperative_workflow_and_run_save(monkeypatch):
    # 1. Uncooperative blocking workflow: task.cancel() still returns promptly and persists Cancelled.
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def stubborn_work(task, context):
        try:
            started.set()
            release.wait(timeout=5.0)
        finally:
            finished.set()

    job1 = _make_job("cancel-uncoop", "stubborn", stubborn_work)
    assert job1.save() is True
    chan1 = Channel()
    assert await chan1.send(job1) == "ok"

    task1 = asyncio.create_task(Worker(chan1).run_once())
    try:
        await _wait_until_set(started)

        task1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task1, timeout=2.0)

        assert job1.status == Status.CANCELLED.value
        durable1 = Job.get_saved(job1.id)
        assert durable1 is not None
        assert durable1.status == Status.CANCELLED.value
    finally:
        release.set()
        finished.wait(timeout=2.0)

    # 2. External cancel during RUN snapshot Job.save(): durable converges to Cancelled.
    save_entered = threading.Event()
    save_release = threading.Event()
    orig_save = Job.save
    ran_wf = []

    def gated_run_save(self):
        if self._current_status() == Status.IN_PROGRESS.value:
            save_entered.set()
            save_release.wait(timeout=5.0)
        return orig_save(self)

    monkeypatch.setattr(Job, "save", gated_run_save)
    job2 = _make_job("cancel-during-run-save", "noop", lambda t, c: ran_wf.append(1))
    assert orig_save(job2) is True
    chan2 = Channel()
    assert await chan2.send(job2) == "ok"

    task2 = asyncio.create_task(Worker(chan2).run_once())
    try:
        await _wait_until_set(save_entered)

        task2.cancel()
        save_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task2, timeout=2.0)

        assert ran_wf == []
        assert job2.status == Status.CANCELLED.value
        durable2 = Job.get_saved(job2.id)
        assert durable2 is not None
        assert durable2.status == Status.CANCELLED.value
    finally:
        save_release.set()


@pytest.mark.asyncio
async def test_worker_external_cancel_keeps_already_terminal_and_ignores_cancelled_wf_error():
    from pypepper.scheduler.worker import _cancel_job_on_external_cancel

    # Already-completed job remains Completed when _cancel_job_on_external_cancel fires late.
    done_job = _make_job("already-done-ext", "ok", lambda t, c: None)
    done_job.apply_event(events.RUN)
    done_job.apply_event(events.COMPLETE)
    assert done_job.save() is True
    _cancel_job_on_external_cancel(done_job)
    assert done_job.status == Status.COMPLETED.value

    # Cancelled workflow exiting with an exception during bounded join does not swallow CancelledError.
    started = threading.Event()
    release = threading.Event()

    def failing_wf(task, context):
        started.set()
        release.wait(timeout=5.0)
        raise RuntimeError("wf error after cancel")

    job = _make_job("cancel-wf-err", "fail-on-exit", failing_wf)
    assert job.save() is True
    chan = Channel()
    assert await chan.send(job) == "ok"

    task = asyncio.create_task(Worker(chan).run_once())
    try:
        await _wait_until_set(started)

        task.cancel()
        deadline = asyncio.get_running_loop().time() + 1.0
        while not job.is_cancelled():
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.01)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.0)

        assert job.status == Status.CANCELLED.value
    finally:
        release.set()


@pytest.mark.asyncio
async def test_worker_external_cancel_already_cancelled_and_compensation_error(monkeypatch):
    from pypepper.scheduler import worker as worker_mod

    # Direct check that _consume_task_exception ignores cancelled inner tasks.
    cancelled_inner = asyncio.create_task(asyncio.sleep(10))
    cancelled_inner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled_inner
    worker_mod._consume_task_exception(cancelled_inner)

    # Case 1: Job already cancelled internally before Worker task gets cancelled externally.
    started = threading.Event()
    release = threading.Event()
    job1_holder: list[Job] = []

    def work1(_task, _ctx):
        job1_holder[0].cancel()
        started.set()
        release.wait(2.0)

    job1 = _make_job("ext-already-cancelled", "w1", work1)
    job1_holder.append(job1)
    assert job1.save() is True
    chan1 = Channel()
    assert await chan1.send(job1) == "ok"

    t1 = asyncio.create_task(Worker(chan1).run_once())
    try:
        await _wait_until_set(started)
        t1.cancel()
        await asyncio.sleep(0.01)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(t1, timeout=2.0)
        assert job1.status == Status.CANCELLED.value
    finally:
        release.set()

    # Case 2: Store error during external cancel compensation is logged without masking CancelledError.
    started2 = threading.Event()
    release2 = threading.Event()

    def work2(_task, _ctx):
        started2.set()
        release2.wait(2.0)

    job2 = _make_job("ext-comp-err", "w2", work2)
    assert job2.save() is True
    chan2 = Channel()
    assert await chan2.send(job2) == "ok"

    def _fail_comp(_job):
        raise RuntimeError("comp store failure")

    monkeypatch.setattr(worker_mod, "persist_snapshot_with_occ_refresh", _fail_comp)
    t2 = asyncio.create_task(Worker(chan2).run_once())
    try:
        await _wait_until_set(started2)
        t2.cancel()
        await asyncio.sleep(0.01)
        release2.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(t2, timeout=2.0)
        assert job2.status == Status.CANCELLED.value
    finally:
        release2.set()


@pytest.mark.asyncio
async def test_worker_run_forever_keeps_first_stopped_redelivery_error(monkeypatch):
    from pypepper.scheduler.worker import JobRedeliveryError

    job1 = _make_job("stop-redeliv-1", "t1", lambda _t, _c: None)
    job2 = _make_job("stop-redeliv-2", "t2", lambda _t, _c: None)
    assert job1.save() is True
    assert job2.save() is True

    chan = Channel()
    assert await chan.send(job1) == "ok"
    assert await chan.send(job2) == "ok"
    chan.request_stop()

    def _always_fail_save(self: Job) -> bool:
        raise RuntimeError(f"save boom for {self.id}")

    monkeypatch.setattr(Job, "save", _always_fail_save)

    with pytest.raises(JobRedeliveryError) as exc_info:
        await asyncio.wait_for(Worker(chan).run_forever(), timeout=2.0)
    assert exc_info.value.reason == "stopped"
    assert exc_info.value.job is job1


@pytest.mark.asyncio
async def test_worker_race_paths_cancelled_before_run_and_follow_durable(monkeypatch):
    # Case 1: Job cancelled concurrently right between pre-RUN get_saved heal check and RUN lock.
    executed: list[str] = []
    job1 = _make_job("cancel-before-run", "t1", lambda _t, _c: executed.append("ran"))
    assert job1.save() is True
    chan1 = Channel()
    assert await chan1.send(job1) == "ok"

    orig_get_saved = Job.get_saved

    def _cancel_on_heal_check(job_id: str):
        rec = orig_get_saved(job_id)
        if job_id == job1.id and not job1.is_cancelled():
            job1.cancel()
        return rec

    monkeypatch.setattr(Job, "get_saved", staticmethod(_cancel_on_heal_check))
    res1 = await Worker(chan1).run_once()
    assert res1 is job1
    assert executed == []
    assert job1.status == Status.CANCELLED.value

    # Case 2: RUN save skipped because durable is InProgress, while local job gets cancelled before follow.
    monkeypatch.setattr(Job, "get_saved", orig_get_saved)
    job2 = _make_job("cancel-before-follow", "t2", lambda _t, _c: executed.append("ran2"))
    assert job2.save() is True
    job2.apply_event(events.RUN)
    assert job2.save() is True

    stale_job2 = _make_job("cancel-before-follow", "t2", lambda _t, _c: executed.append("ran2"))
    stale_job2.id = job2.id
    assert stale_job2._current_status() == Status.SCHEDULED.value
    chan2 = Channel()
    assert await chan2.send(stale_job2) == "ok"

    get_calls = 0

    def _cancel_before_follow(job_id: str):
        nonlocal get_calls
        rec = orig_get_saved(job_id)
        if job_id == job2.id:
            get_calls += 1
            if get_calls >= 2 and rec is not None and not stale_job2.is_cancelled():
                stale_job2.cancel()
        return rec

    monkeypatch.setattr(Job, "get_saved", staticmethod(_cancel_before_follow))
    res2 = await Worker(chan2).run_once()
    assert res2 is stale_job2
    assert executed == []
    assert stale_job2.status == Status.CANCELLED.value


@pytest.mark.asyncio
async def test_worker_workflow_error_cancel_races_during_terminal_fail(monkeypatch):
    from pypepper.scheduler import worker as worker_mod

    # Case 1: _transition_and_save_terminal returns False because cancel beat FAIL.
    job1 = _make_job("wf-fail-cancel-beat", "t1", lambda _t, _c: (_ for _ in ()).throw(RuntimeError("wf boom")))
    assert job1.save() is True
    chan1 = Channel()
    assert await chan1.send(job1) == "ok"

    orig_term = worker_mod._transition_and_save_terminal

    def _cancel_then_term(job: Job, event):
        if job.id == job1.id:
            job.cancel()
        return orig_term(job, event)

    monkeypatch.setattr(worker_mod, "_transition_and_save_terminal", _cancel_then_term)
    res1 = await Worker(chan1).run_once()
    assert res1 is job1
    assert job1.status == Status.CANCELLED.value

    # Case 2: Cancel happens and Cancelled persist raises while handling workflow error -> raises save_exc from e.
    job2 = _make_job("wf-fail-cancel-save-err", "t2", lambda _t, _c: (_ for _ in ()).throw(ValueError("wf fail")))
    assert job2.save() is True
    chan2 = Channel()
    assert await chan2.send(job2) == "ok"

    def _cancel_and_fail_save(job: Job, event):
        if job.id == job2.id:
            job.cancel()
            raise RuntimeError("cancel persist failed")
        return orig_term(job, event)

    monkeypatch.setattr(worker_mod, "_transition_and_save_terminal", _cancel_and_fail_save)
    with pytest.raises(RuntimeError, match="cancel persist failed") as exc_info:
        await Worker(chan2).run_once()
    assert isinstance(exc_info.value.__cause__, ValueError)
