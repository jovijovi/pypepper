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
