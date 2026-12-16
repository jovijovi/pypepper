"""Job / Worker cancel path tests."""

from __future__ import annotations

import asyncio
import contextlib
from threading import Event as ThreadEvent

import pytest

from pypepper.exceptions import InternalException
from pypepper.scheduler import events
from pypepper.scheduler.channel import Channel
from pypepper.scheduler.executor import CallableExecutor
from pypepper.scheduler.job import CANCEL_EVENT_KEY, Job
from pypepper.scheduler.status import Status
from pypepper.scheduler.store import JobRecord, reset_job_store, set_job_store
from pypepper.scheduler.store.memory import InMemoryJobStore
from pypepper.scheduler.task import Task
from pypepper.scheduler.worker import Worker
from pypepper.scheduler.workflow import Workflow


@pytest.fixture(autouse=True)
def _fresh_job_store():
    from pypepper.common.config import config

    reset_job_store()
    config.mark_scheduler_job_store_applied()
    yield
    reset_job_store()
    config.mark_scheduler_job_store_applied()


def _assert_cancelled(job: Job) -> None:
    assert job.is_cancelled()
    assert job._fsm.current().value == Status.CANCELLED
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.CANCELLED.value


def _workflow(work, *, name: str = "step1", channel_id: str = "cancel-ch") -> Workflow:
    workflow = Workflow()
    workflow.add_task(
        Task(
            channel_id=channel_id,
            dag_id="dag",
            fingerprint=f"fp-{name}",
            name=name,
            category="c",
            description="",
            tags=[],
            executor=CallableExecutor(work),
        )
    )
    return workflow


def _job_with_workflow(work, *, channel_id: str = "cancel-ch") -> Job:
    job = Job(category="test", channel_id=channel_id)
    job.workflows = [_workflow(work, channel_id=channel_id)]
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    return job


def test_cancel_from_scheduled_persists_cancelled():
    job = Job(category="test", channel_id="cancel-sched")
    job.scheduled()
    assert job._fsm.current().value == Status.SCHEDULED

    job.cancel()
    _assert_cancelled(job)


def test_cancel_from_in_progress_persists_cancelled():
    job = Job(category="test", channel_id="cancel-run")
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    job.apply_event(events.RUN)
    job.save()

    job.cancel()
    _assert_cancelled(job)


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(lambda j: None, id="unknown"),
        pytest.param(
            lambda j: (j.apply_event(events.INIT), None)[1],
            id="initializing",
        ),
        pytest.param(
            lambda j: (
                j.apply_event(events.INIT),
                j.apply_event(events.SCHEDULE),
                j.apply_event(events.RUN),
                j.apply_event(events.COMPLETE),
                j.save(),
            ),
            id="completed",
        ),
        pytest.param(
            lambda j: (
                j.apply_event(events.INIT),
                j.apply_event(events.SCHEDULE),
                j.apply_event(events.RUN),
                j.apply_event(events.FAIL),
                j.save(),
            ),
            id="failed",
        ),
        pytest.param(
            lambda j: (
                j.apply_event(events.INIT),
                j.apply_event(events.SCHEDULE),
                j.cancel(),
            ),
            id="already-cancelled",
        ),
    ],
)
def test_cancel_illegal_states_raise_without_dirty_write(setup):
    job = Job(category="test", channel_id="cancel-illegal")
    setup(job)
    before = Job.get_saved(job.id)
    before_status = before.status if before else None
    before_fsm = job._fsm.current().value if job._fsm.current() else None

    with pytest.raises(InternalException):
        job.cancel()

    assert (job._fsm.current().value if job._fsm.current() else None) == before_fsm
    after = Job.get_saved(job.id)
    after_status = after.status if after else None
    assert after_status == before_status


def test_fsm_cancel_transition_from_scheduled_and_in_progress():
    machine = events.build_scheduler_fsm()
    assert machine.on(events.INIT).error is None
    assert machine.on(events.SCHEDULE).error is None
    assert machine.on(events.CANCEL).error is None
    assert machine.current().value == Status.CANCELLED

    machine2 = events.build_scheduler_fsm()
    assert machine2.on(events.INIT).error is None
    assert machine2.on(events.SCHEDULE).error is None
    assert machine2.on(events.RUN).error is None
    assert machine2.on(events.CANCEL).error is None
    assert machine2.current().value == Status.CANCELLED


def test_cancel_save_failure_keeps_fsm_cancelled():
    class _FailCancelledStore(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            if record.status == Status.CANCELLED.value:
                raise RuntimeError("cancel-persist-failed")
            return super().put(record)

    set_job_store(_FailCancelledStore())
    job = Job(category="test", channel_id="cancel-save-fail")
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    job.save()

    with pytest.raises(RuntimeError, match="cancel-persist-failed"):
        job.cancel()

    assert job.is_cancelled()
    assert job._fsm.current().value == Status.CANCELLED
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.SCHEDULED.value


@pytest.mark.asyncio
async def test_worker_skips_already_cancelled_job():
    executed = []

    def work(task, context):
        executed.append(task.name)
        return "ok"

    job = _job_with_workflow(work)
    job.cancel()
    _assert_cancelled(job)

    chan = Channel()
    await chan.send(job)
    processed = await Worker(chan).run_once()

    assert processed is job
    assert executed == []
    _assert_cancelled(job)
    assert job.status != Status.IN_PROGRESS.value


@pytest.mark.asyncio
async def test_worker_does_not_complete_when_cancelled_mid_run():
    hold = {"cancel_job": None}

    def work(task, context):
        job = hold["cancel_job"]
        assert job is not None
        job.cancel()
        return "ok"

    job = _job_with_workflow(work)
    hold["cancel_job"] = job
    job.save()

    chan = Channel()
    await chan.send(job)
    processed = await Worker(chan).run_once()

    assert processed is job
    _assert_cancelled(job)


@pytest.mark.asyncio
async def test_executor_polls_cancel_event_on_execute_context():
    """``execute``'s context argument must see the same Event ``Job.cancel()`` sets."""
    seen: list[ThreadEvent | None] = []
    started = ThreadEvent()
    proceed = ThreadEvent()

    def work(task, context):
        token = None if context is None else context.context.get(CANCEL_EVENT_KEY)
        seen.append(token)
        started.set()
        proceed.wait(timeout=2)
        return token is not None and token.is_set()

    job = _job_with_workflow(work, channel_id="cancel-exec-ctx")
    job.save()
    chan = Channel()
    await chan.send(job)

    async def _cancel_after_start() -> None:
        await asyncio.to_thread(started.wait, 2)
        job.cancel()
        proceed.set()

    cancel_task = asyncio.create_task(_cancel_after_start())
    processed = await Worker(chan).run_once()
    await cancel_task

    job_token = job.context.context.get(CANCEL_EVENT_KEY)
    assert processed is job
    assert seen == [job_token]
    assert job_token is not None
    assert job_token.is_set()
    _assert_cancelled(job)


@pytest.mark.asyncio
async def test_worker_skips_second_workflow_when_cancelled_between():
    executed = []
    hold = {"job": None}

    def work1(task, context):
        executed.append(task.name)
        hold["job"].cancel()
        return "ok"

    def work2(task, context):
        executed.append(task.name)
        return "ok"

    job = Job(category="test", channel_id="cancel-multi-wf")
    job.workflows = [
        _workflow(work1, name="wf1", channel_id="cancel-multi-wf"),
        _workflow(work2, name="wf2", channel_id="cancel-multi-wf"),
    ]
    hold["job"] = job
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    job.save()

    chan = Channel()
    await chan.send(job)
    await Worker(chan).run_once()

    assert executed == ["wf1"]
    _assert_cancelled(job)


@pytest.mark.asyncio
async def test_worker_ignores_workflow_error_after_cancel():
    hold = {"job": None}

    def work(task, context):
        hold["job"].cancel()
        raise RuntimeError("workflow-boom")

    job = _job_with_workflow(work)
    hold["job"] = job
    job.save()

    chan = Channel()
    await chan.send(job)
    processed = await Worker(chan).run_once()

    assert processed is job
    _assert_cancelled(job)
    assert Job.get_saved(job.id).status != Status.FAILED.value


@pytest.mark.asyncio
async def test_worker_rethrows_when_cancel_persist_lags_after_workflow_error():
    class _FailCancelledStore(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            if record.status == Status.CANCELLED.value:
                raise RuntimeError("cancel-persist-failed")
            return super().put(record)

    set_job_store(_FailCancelledStore())
    hold = {"job": None}

    def work(task, context):
        with pytest.raises(RuntimeError, match="cancel-persist-failed"):
            hold["job"].cancel()
        # FSM already Cancelled; raise so Worker hits the except+cancelled path
        raise RuntimeError("workflow-boom")

    job = _job_with_workflow(work)
    hold["job"] = job
    job.save()

    chan = Channel()
    await chan.send(job)
    with pytest.raises(RuntimeError, match="cancel-persist-failed"):
        await Worker(chan).run_once()

    assert job.is_cancelled()
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.IN_PROGRESS.value


@pytest.mark.asyncio
async def test_worker_run_persist_fail_skips_restore_when_cancel_won():
    """RUN save fails while cancel already applied: keep Cancelled, do not restore Scheduled."""

    class _RaceStore(InMemoryJobStore):
        job: Job | None = None

        def put(self, record: JobRecord) -> bool:
            if record.status == Status.IN_PROGRESS.value:
                assert self.job is not None
                # Concurrent cancel wins after RUN applied in memory.
                self.job.apply_event(events.CANCEL)
                raise RuntimeError("run-persist-failed")
            if record.status == Status.FAILED.value:
                raise RuntimeError("fail-persist-failed")
            return super().put(record)

    store = _RaceStore()
    set_job_store(store)
    executed = []

    def work(task, context):
        executed.append(task.name)
        return "ok"

    job = _job_with_workflow(work, channel_id="cancel-run-race")
    store.job = job
    job.save()

    chan = Channel()
    await chan.send(job)
    with pytest.raises(RuntimeError, match="run-persist-failed"):
        await Worker(chan).run_once()

    assert executed == []
    assert job.is_cancelled()
    assert job._fsm.current().value == Status.CANCELLED
    # Must not have been restored to Scheduled.
    assert job.status != Status.SCHEDULED.value
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.CANCELLED.value


@pytest.mark.asyncio
async def test_worker_run_persist_fail_cancel_won_but_cancelled_save_fails():
    """Cancel wins after RUN, but Cancelled persist also fails: keep Cancelled, retry save only."""

    class _RaceStore(InMemoryJobStore):
        job: Job | None = None

        def put(self, record: JobRecord) -> bool:
            if record.status == Status.IN_PROGRESS.value:
                assert self.job is not None
                self.job.apply_event(events.CANCEL)
                raise RuntimeError("run-persist-failed")
            if record.status == Status.FAILED.value:
                raise RuntimeError("fail-persist-failed")
            if record.status == Status.CANCELLED.value:
                raise RuntimeError("cancel-persist-failed")
            return super().put(record)

    store = _RaceStore()
    set_job_store(store)
    executed: list[str] = []

    def work(task, context):
        executed.append(task.name)
        return "ok"

    job = _job_with_workflow(work, channel_id="cancel-save-fail")
    store.job = job
    job.save()

    chan = Channel()
    await chan.send(job)
    with pytest.raises(RuntimeError, match="cancel-persist-failed"):
        await Worker(chan).run_once()

    assert executed == []
    assert job.is_cancelled()
    assert job.status != Status.SCHEDULED.value
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.SCHEDULED.value


@pytest.mark.asyncio
async def test_channel_stop_does_not_cancel_queued_job():
    executed = []

    def work(task, context):
        executed.append(task.name)
        return "ok"

    job = _job_with_workflow(work, channel_id="stop-vs-cancel")
    job.save()

    chan = Channel()
    await chan.send(job)
    chan.request_stop()
    worker = Worker(chan)
    processed = await worker.run_once()
    assert processed is job
    assert executed == ["step1"]
    assert not job.is_cancelled()
    assert job._fsm.current().value == Status.COMPLETED
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.COMPLETED.value
    assert await worker.run_once() is None


def test_cancel_invalid_state_does_not_pollute_cancel_event():
    job = Job(category="test", channel_id="cancel-invalid-token")
    assert job._cancel_event.is_set() is False

    with pytest.raises(InternalException):
        job.cancel()

    assert job._cancel_event.is_set() is False


@pytest.mark.asyncio
async def test_worker_slow_job_store_does_not_block_event_loop():
    import time as time_mod

    class _SlowStore(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            time_mod.sleep(0.08)
            return super().put(record)

    set_job_store(_SlowStore())
    job = _job_with_workflow(lambda t, c: "ok", channel_id="slow-store-ch")
    job.save()

    chan = Channel()
    await chan.send(job)

    ticks = 0
    stop_ticking = asyncio.Event()

    async def _heartbeat() -> None:
        nonlocal ticks
        while not stop_ticking.is_set():
            ticks += 1
            await asyncio.sleep(0.015)

    hb = asyncio.create_task(_heartbeat())
    try:
        await Worker(chan).run_once()
    finally:
        stop_ticking.set()
        await hb

    # Two slow puts (~160ms total) must allow the event loop heartbeat to tick multiple times.
    assert ticks >= 4
    assert job.status == Status.COMPLETED.value


def test_job_concurrent_cancel_and_complete_keeps_fsm_and_status_consistent():
    from concurrent.futures import ThreadPoolExecutor

    for _ in range(30):
        job = Job(category="race", channel_id="race-ch")
        job.apply_event(events.INIT)
        job.apply_event(events.SCHEDULE)
        job.apply_event(events.RUN)
        job.save()

        def _do_cancel(j: Job = job) -> None:
            with contextlib.suppress(InternalException):
                j.cancel()

        def _do_complete(j: Job = job) -> None:
            try:
                j.apply_event(events.COMPLETE)
                j.save()
            except InternalException:
                pass

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_do_cancel)
            f2 = pool.submit(_do_complete)
            f1.result()
            f2.result()

        assert job._fsm.current() is not None
        assert job.status == job._fsm.current().value
        assert job.status in (Status.CANCELLED.value, Status.COMPLETED.value)


def test_job_save_skips_post_update_get_once_persisted_and_from_record_sets_persisted():
    class _CountingStore(InMemoryJobStore):
        def __init__(self) -> None:
            super().__init__()
            self.get_calls = 0

        def get(self, job_id: str) -> JobRecord | None:
            self.get_calls += 1
            return super().get(job_id)

    store = _CountingStore()
    set_job_store(store)

    job = Job(category="test", channel_id="persisted-fast-path")
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    assert job.save() is True
    assert store.get_calls == 1
    assert job._persisted is True

    # Subsequent update uses OCC increment without an extra store.get() round-trip.
    job.apply_event(events.RUN)
    assert job.save() is True
    assert store.get_calls == 1
    assert job.version == 2

    # Rehydrated jobs start with _persisted=True and also avoid redundant post-put store.get().
    durable = store.get(job.id)
    assert durable is not None
    get_before = store.get_calls
    rehydrated = Job.from_record(durable)
    assert rehydrated._persisted is True
    rehydrated.apply_event(events.INIT)
    rehydrated.apply_event(events.SCHEDULE)
    rehydrated.apply_event(events.RUN)
    rehydrated.apply_event(events.COMPLETE)
    assert rehydrated.save() is True
    assert store.get_calls == get_before
    assert rehydrated.version == 3


def test_cancel_refreshes_stale_occ_version_and_raises_on_terminal_conflict():
    from pypepper.scheduler.store import get_job_store

    prev_store = get_job_store()
    store = InMemoryJobStore()
    set_job_store(store)
    try:
        job = Job(category="cancel-occ", channel_id="cancel-occ")
        job.apply_event(events.INIT)
        job.apply_event(events.SCHEDULE)
        assert job.save() is True
        # Store moves to InProgress (version=2) behind the caller's stale version=1 handle.
        cur = store.get(job.id)
        assert cur is not None
        assert store.put(
            JobRecord(
                id=cur.id,
                category=cur.category,
                channel_id=cur.channel_id,
                status=Status.IN_PROGRESS.value,
                created=cur.created,
                updated="2026-01-01T00:00:05Z",
                workflow_count=0,
                version=cur.version,
            )
        )
        assert job.version == 1

        job.cancel()
        durable = store.get(job.id)
        assert durable is not None
        assert durable.status == Status.CANCELLED.value
        assert durable.version == 3
        assert job.version == 3

        # Terminal conflict in durable store (Completed) must raise rather than silently returning.
        job2 = Job(category="cancel-conflict", channel_id="cancel-conflict")
        job2.apply_event(events.INIT)
        job2.apply_event(events.SCHEDULE)
        assert job2.save() is True
        cur2 = store.get(job2.id)
        assert cur2 is not None
        assert store.put(
            JobRecord(
                id=cur2.id,
                category=cur2.category,
                channel_id=cur2.channel_id,
                status=Status.COMPLETED.value,
                created=cur2.created,
                updated="2026-01-01T00:00:06Z",
                workflow_count=0,
                version=cur2.version,
            )
        )
        prev_ver = job2.version
        prev_updated = job2.updated
        with pytest.raises(RuntimeError, match="Cancelled persist skipped"):
            job2.cancel()
        assert job2.status == Status.CANCELLED.value
        assert job2.version == prev_ver
        assert job2.updated == prev_updated
        durable2 = store.get(job2.id)
        assert durable2 is not None
        assert durable2.status == Status.COMPLETED.value

        # Even when store has earlier InProgress with bumped version, if retry put fails, do not mutate version.
        job3 = Job(category="cancel-occ-fail-retry", channel_id="cancel-occ-fail-retry")
        job3.apply_event(events.INIT)
        job3.apply_event(events.SCHEDULE)
        assert job3.save() is True
        cur3 = store.get(job3.id)
        assert cur3 is not None
        assert store.put(
            JobRecord(
                id=cur3.id,
                category=cur3.category,
                channel_id=cur3.channel_id,
                status=Status.IN_PROGRESS.value,
                created=cur3.created,
                updated="2026-01-01T00:00:07Z",
                workflow_count=0,
                version=cur3.version,
            )
        )
        orig_put = store.put
        calls = {"n": 0}

        def reject_all_puts(record):
            calls["n"] += 1
            return False

        store.put = reject_all_puts  # type: ignore[method-assign]
        try:
            ver_before = job3.version
            upd_before = job3.updated
            with pytest.raises(RuntimeError, match="Cancelled persist skipped"):
                job3.cancel()
            assert calls["n"] == 2
            assert job3.version == ver_before
            assert job3.updated == upd_before
        finally:
            store.put = orig_put  # type: ignore[method-assign]
    finally:
        set_job_store(prev_store)


@pytest.mark.asyncio
async def test_worker_atomic_cancel_beats_complete_and_fail_restore():
    from pypepper.scheduler.store import get_job_store
    from pypepper.scheduler.worker import (
        _force_failed_lifecycle,
        _JobAlreadyCancelledError,
        _transition_and_save_terminal,
    )

    prev_store = get_job_store()
    store = InMemoryJobStore()
    set_job_store(store)
    try:
        # 1. Cancel winning right before _transition_and_save_terminal(COMPLETE) does not crash.
        job = Job(category="race-complete", channel_id="race-complete")
        wf = Workflow()
        wf.add_task(
            Task(
                channel_id="race-complete",
                dag_id="d",
                fingerprint="f",
                name="t",
                category="test",
                description="",
                tags=[],
                executor=CallableExecutor(lambda t, c: job.cancel()),
            )
        )
        job.workflows.append(wf)
        job.apply_event(events.INIT)
        job.apply_event(events.SCHEDULE)
        assert job.save() is True
        chan = Channel()
        assert await chan.send(job) == "ok"
        await Worker(chan).run_once()
        assert job.status == Status.CANCELLED.value
        durable = store.get(job.id)
        assert durable is not None
        assert durable.status == Status.CANCELLED.value

        # Calling _transition_and_save_terminal directly on already Cancelled job returns False cleanly.
        assert _transition_and_save_terminal(job, events.COMPLETE) is False

        # 2. _force_failed_lifecycle and pre-RUN restore must never overwrite Cancelled.
        job2 = Job(category="race-fail-restore", channel_id="race-fail-restore")
        job2.apply_event(events.INIT)
        job2.apply_event(events.SCHEDULE)
        prev_state = job2._fsm.current()
        assert job2.save() is True
        job2.cancel()
        with pytest.raises(_JobAlreadyCancelledError):
            _force_failed_lifecycle(job2)
        assert job2.status == Status.CANCELLED.value

        # Simulate RUN persist fail where job was cancelled concurrently.
        worker2 = Worker(Channel())
        with pytest.raises(RuntimeError, match="run-persist-err"):
            await worker2._fail_or_restore_after_run_persist(
                job2,
                prev_state,
                Status.SCHEDULED.value,
                RuntimeError("run-persist-err"),
            )
        assert job2.status == Status.CANCELLED.value
    finally:
        set_job_store(prev_store)


def test_persist_snapshot_with_occ_refresh_syncs_version_when_durable_matches_desired():
    from pypepper.scheduler.job import persist_snapshot_with_occ_refresh
    from pypepper.scheduler.store import get_job_store

    prev_store = get_job_store()
    store = InMemoryJobStore()
    set_job_store(store)
    try:
        job = Job(category="occ-sync", channel_id="occ-sync")
        job.apply_event(events.INIT)
        job.apply_event(events.SCHEDULE)
        assert job.save() is True
        cur = store.get(job.id)
        assert cur is not None

        # External writer advances durable snapshot to Completed @ version=4.
        assert store.put(
            JobRecord(
                id=cur.id,
                category=cur.category,
                channel_id=cur.channel_id,
                status=Status.IN_PROGRESS.value,
                created=cur.created,
                updated="2026-01-01T00:00:05Z",
                workflow_count=0,
                version=1,
            )
        )
        assert store.put(
            JobRecord(
                id=cur.id,
                category=cur.category,
                channel_id=cur.channel_id,
                status=Status.COMPLETED.value,
                created=cur.created,
                updated="2026-01-01T00:00:08Z",
                workflow_count=0,
                version=2,
            )
        )
        assert store.put(
            JobRecord(
                id=cur.id,
                category=cur.category,
                channel_id=cur.channel_id,
                status=Status.COMPLETED.value,
                created=cur.created,
                updated="2026-01-01T00:00:09Z",
                workflow_count=0,
                version=3,
            )
        )

        # Local handle advances FSM -> Completed with stale version=1.
        job.apply_event(events.RUN)
        job.apply_event(events.COMPLETE)
        assert job.version == 1

        # persist_snapshot_with_occ_refresh sees durable already holds Completed -> returns True and syncs version=4.
        assert persist_snapshot_with_occ_refresh(job) is True
        assert job.version == 4
        assert job.updated == "2026-01-01T00:00:09Z"
        assert job._persisted is True

        # Subsequent same-status update now succeeds using synced version=4.
        assert job.save() is True
        assert job.version == 5
    finally:
        set_job_store(prev_store)


def test_persist_snapshot_with_occ_refresh_skips_version_sync_if_job_transitioned():
    from pypepper.scheduler.job import persist_snapshot_with_occ_refresh
    from pypepper.scheduler.store import get_job_store

    prev_store = get_job_store()
    store = InMemoryJobStore()
    set_job_store(store)
    try:
        job = Job(category="occ-race", channel_id="occ-race")
        job.apply_event(events.INIT)
        job.apply_event(events.SCHEDULE)
        assert job.save() is True
        cur = store.get(job.id)
        assert cur is not None

        # External writer advances durable snapshot to InProgress @ version=2.
        assert store.put(
            JobRecord(
                id=cur.id,
                category=cur.category,
                channel_id=cur.channel_id,
                status=Status.IN_PROGRESS.value,
                created=cur.created,
                updated="2026-01-01T00:00:05Z",
                workflow_count=0,
                version=1,
            )
        )
        job.apply_event(events.RUN)
        assert job.version == 1

        orig_get = store.get

        def racing_get(job_id: str) -> JobRecord | None:
            rec = orig_get(job_id)
            if rec is not None and not job.is_cancelled():
                job.apply_event(events.CANCEL)
            return rec

        store.get = racing_get  # type: ignore[method-assign]
        # Durable is InProgress (matches desired_status before lock), while local job transitioned to Cancelled.
        assert persist_snapshot_with_occ_refresh(job) is True
        assert job._current_status() == Status.CANCELLED.value
        assert job.version == 1
    finally:
        set_job_store(prev_store)
