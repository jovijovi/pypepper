"""Executor registry, Job.from_record, OCC skip, Worker heal, durable follow."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from threading import Event

import pytest

from pypepper.fsm.fsm import State
from pypepper.scheduler import events
from pypepper.scheduler.channel import Channel, manager
from pypepper.scheduler.executor import CallableExecutor, executor_registry
from pypepper.scheduler.job import CANCEL_EVENT_KEY, Job, JobRequeuedError
from pypepper.scheduler.status import Status
from pypepper.scheduler.store import JobRecord, get_job_store, reset_job_store, set_job_store
from pypepper.scheduler.store.memory import InMemoryJobStore
from pypepper.scheduler.task import Task
from pypepper.scheduler.worker import Worker
from pypepper.scheduler.workflow import Workflow


@pytest.fixture(autouse=True)
def _fresh_job_store():
    from pypepper.common.config import config

    reset_job_store()
    config.mark_scheduler_job_store_applied()
    executor_registry.clear()
    yield
    executor_registry.clear()
    reset_job_store()
    config.mark_scheduler_job_store_applied()


def _task(name: str, executor, *, executor_id: str | None = None, **kwargs) -> Task:
    return Task(
        channel_id="ch",
        dag_id="dag",
        fingerprint=f"fp-{name}",
        name=name,
        category="c",
        description="",
        tags=[],
        executor=executor,
        executor_id=executor_id,
        **kwargs,
    )


def test_to_record_omits_payload_without_executor_id():
    workflow = Workflow()
    workflow.add_task(_task("anon", CallableExecutor(lambda t, c: None)))
    job = Job(category="x", channel_id="payload-none")
    job.workflows = [workflow]
    assert job.to_record().payload is None


def test_from_record_roundtrip_runs_on_worker():
    executed: list[str] = []

    def work(task, context):
        executed.append(task.name)
        return "ok"

    executor_registry.register("echo", CallableExecutor(work))
    workflow = Workflow()
    workflow.add_task(_task("step", CallableExecutor(work), executor_id="echo"))
    job = Job(category="demo", channel_id="rehydrate")
    job.workflows = [workflow]
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    assert job.save() is True
    record = Job.get_saved(job.id)
    assert record is not None
    assert record.payload is not None

    restored = Job.from_record(record)
    assert restored.status == Status.UNKNOWN.value
    assert restored._fsm.current() is not None
    assert restored._fsm.current().value == Status.UNKNOWN
    try:
        restored.scheduled()
        chan = manager.available("rehydrate")
        asyncio.run(Worker(chan).run_once())
        assert executed == ["step"]
    finally:
        manager.remove("rehydrate")


def _payload_task(**overrides) -> dict:
    spec = {
        "channel_id": "ch",
        "dag_id": "d",
        "fingerprint": "f",
        "name": "n",
        "category": "c",
        "executor_id": "echo",
    }
    spec.update(overrides)
    return spec


def test_from_record_missing_executor_id_raises():
    record = JobRecord(
        id="missing-exec-id",
        category="x",
        channel_id="ch",
        status=Status.SCHEDULED.value,
        created="t0",
        updated="t0",
        payload={"workflows": [{"tasks": [_payload_task(executor_id="")]}]},
    )
    with pytest.raises(ValueError, match="missing executor_id"):
        Job.from_record(record)


def test_from_record_restores_spec_id_and_skips_absent_id():
    executor_registry.register("echo", CallableExecutor(lambda t, c: None))
    with_id = Job.from_record(
        JobRecord(
            id="with-task-id",
            category="x",
            channel_id="ch",
            status=Status.SCHEDULED.value,
            created="t0",
            updated="t0",
            payload={"workflows": [{"tasks": [_payload_task(id="task-fixed")]}]},
        )
    )
    assert with_id.workflows[0].tasks[0].id == "task-fixed"

    without_id = Job.from_record(
        JobRecord(
            id="without-task-id",
            category="x",
            channel_id="ch",
            status=Status.SCHEDULED.value,
            created="t0",
            updated="t0",
            payload={"workflows": [{"tasks": [_payload_task()]}]},
        )
    )
    assert without_id.workflows[0].tasks[0].id != "task-fixed"
    assert without_id.workflows[0].tasks[0].executor_id == "echo"


def test_from_record_without_payload_leaves_empty_workflows():
    record = JobRecord(
        id="no-payload",
        category="x",
        channel_id="ch",
        status=Status.SCHEDULED.value,
        created="t0",
        updated="t0",
    )
    restored = Job.from_record(record)
    assert restored.workflows == []
    assert restored.status == Status.UNKNOWN.value


def test_save_skips_version_refresh_when_get_returns_none():
    class _PutOkGetNone(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            return True

        def get(self, job_id: str) -> JobRecord | None:
            return None

    set_job_store(_PutOkGetNone())
    job = Job(category="x", channel_id="save-get-none")
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    before = job.version
    assert job.save() is True
    assert job.version == before


def test_from_record_unknown_executor_id_raises():
    record = JobRecord(
        id="missing-exec",
        category="x",
        channel_id="ch",
        status=Status.SCHEDULED.value,
        created="t0",
        updated="t0",
        payload={
            "workflows": [
                {
                    "tasks": [
                        {
                            "executor_id": "nope",
                            "channel_id": "ch",
                            "dag_id": "d",
                            "fingerprint": "f",
                            "name": "n",
                            "category": "c",
                        }
                    ]
                }
            ]
        },
    )
    with pytest.raises(ValueError, match="unknown executor_id"):
        Job.from_record(record)


def test_put_skips_stale_version():
    store = get_job_store()
    first = JobRecord(
        id="occ-1",
        category="a",
        channel_id="ch",
        status=Status.SCHEDULED.value,
        created="t0",
        updated="t0",
        version=1,
    )
    assert store.put(first) is True
    assert (
        store.put(
            JobRecord(
                id="occ-1",
                category="a",
                channel_id="ch",
                status=Status.IN_PROGRESS.value,
                created="t0",
                updated="t1",
                version=1,
            )
        )
        is True
    )
    got = store.get("occ-1")
    assert got is not None
    assert got.version == 2
    assert got.status == Status.IN_PROGRESS.value
    assert (
        store.put(
            JobRecord(
                id="occ-1",
                category="a",
                channel_id="ch",
                status=Status.COMPLETED.value,
                created="t0",
                updated="t2",
                version=1,
            )
        )
        is False
    )
    skipped = store.get("occ-1")
    assert skipped is not None
    assert skipped.status == Status.IN_PROGRESS.value
    assert skipped.version == 2


def test_job_save_refreshes_version_after_put():
    job = Job(category="x", channel_id="occ-save")
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    assert job.save() is True
    assert job.version == 1
    job.apply_event(events.RUN)
    assert job.save() is True
    assert job.version == 2


def test_apply_event_syncs_status_and_save_skip_keeps_it():
    job = Job(category="x", channel_id="apply-sync")
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    assert job.status == Status.SCHEDULED.value
    get_job_store().put(
        JobRecord(
            id=job.id,
            category=job.category,
            channel_id=job.channel_id,
            status=Status.COMPLETED.value,
            created=job.created,
            updated=job.updated,
            version=1,
        )
    )
    before_updated = job.updated
    before_version = job.version
    assert job.save() is False
    assert job.status == Status.SCHEDULED.value
    assert job.updated == before_updated
    assert job.version == before_version


def test_cancel_sets_context_event():
    job = Job(category="x", channel_id="cancel-token")
    token = job.context.context.get(CANCEL_EVENT_KEY)
    assert isinstance(token, Event)
    assert not token.is_set()
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    job.cancel()
    assert token.is_set()
    assert job.is_cancelled()


@pytest.mark.asyncio
async def test_worker_heals_missing_scheduled_then_runs():
    executed: list[int] = []
    statuses: list[str] = []

    class _RecordingStore(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            statuses.append(record.status)
            return super().put(record)

    def work(task, context):
        executed.append(1)
        return "ok"

    set_job_store(_RecordingStore())
    workflow = Workflow()
    workflow.add_task(_task("heal", CallableExecutor(work)))
    job = Job(category="x", channel_id="heal-ch")
    job.workflows = [workflow]
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    chan = Channel()
    await chan.send(job)
    assert Job.get_saved(job.id) is None
    await Worker(chan).run_once()
    assert executed == [1]
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.COMPLETED.value
    assert statuses[0] == Status.SCHEDULED.value
    assert statuses.index(Status.SCHEDULED.value) < statuses.index(Status.IN_PROGRESS.value)


def test_worker_heals_after_dispatch_save_failure():
    import asyncio

    class _FailPut(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            raise RuntimeError("dispatch-save-failed")

    executed: list[str] = []

    def work(task, context):
        executed.append(task.name)
        return "ok"

    inner = InMemoryJobStore()
    set_job_store(_FailPut())
    channel_id = "heal-after-dispatch"
    manager.remove(channel_id)
    workflow = Workflow()
    workflow.add_task(_task("step", CallableExecutor(work)))
    job = Job(category="x", channel_id=channel_id)
    job.workflows = [workflow]
    try:
        with pytest.raises(RuntimeError, match="dispatch-save-failed"):
            job.scheduled()
        assert Job.get_saved(job.id) is None
        set_job_store(inner)
        chan = manager.get(channel_id)
        assert chan is not None
        asyncio.run(Worker(chan).run_once())
        saved = Job.get_saved(job.id)
        assert saved is not None
        assert saved.status == Status.COMPLETED.value
        assert executed == ["step"]
    finally:
        manager.remove(channel_id)


@pytest.mark.asyncio
async def test_run_skip_when_durable_cancelled_does_not_execute():
    executed: list[int] = []

    def work(task, context):
        executed.append(1)
        return "ok"

    workflow = Workflow()
    workflow.add_task(_task("skip", CallableExecutor(work)))
    job = Job(category="x", channel_id="cancel-race")
    job.workflows = [workflow]
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    job.save()
    job.cancel()
    job.restore_lifecycle(State(Status.SCHEDULED), Status.SCHEDULED.value)
    chan = Channel()
    await chan.send(job)
    await Worker(chan).run_once()
    assert executed == []
    assert job.is_cancelled()
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.CANCELLED.value


def _skip_job(channel_id: str, executed: list[int]) -> Job:
    workflow = Workflow()
    workflow.add_task(_task("skip", CallableExecutor(lambda t, c: executed.append(1) or "ok")))
    job = Job(category="x", channel_id=channel_id)
    job.workflows = [workflow]
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    return job


@pytest.mark.asyncio
async def test_run_skip_when_durable_in_progress_does_not_execute():
    executed: list[int] = []
    job = _skip_job("in-progress-race", executed)
    assert job.save() is True
    seeded = replace(job.to_record(), status=Status.IN_PROGRESS.value, updated="t-run")
    assert get_job_store().put(seeded) is True
    chan = Channel()
    await chan.send(job)
    await Worker(chan).run_once()
    assert executed == []
    assert job.status == Status.IN_PROGRESS.value


@pytest.mark.asyncio
async def test_run_skip_when_durable_completed_does_not_execute():
    executed: list[int] = []
    job = _skip_job("completed-race", executed)
    assert job.save() is True
    seeded = replace(job.to_record(), status=Status.COMPLETED.value, updated="t-done")
    assert get_job_store().put(seeded) is True
    chan = Channel()
    await chan.send(job)
    await Worker(chan).run_once()
    assert executed == []
    assert job.status == Status.COMPLETED.value


@pytest.mark.asyncio
async def test_worker_heal_persist_skip_prefers_failed():
    executed: list[int] = []

    class _SkipScheduled(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            if record.status == Status.SCHEDULED.value:
                return False
            return super().put(record)

    set_job_store(_SkipScheduled())
    job = _skip_job("heal-skip-failed", executed)
    chan = Channel()
    await chan.send(job)
    with pytest.raises(RuntimeError, match="Scheduled persist failed before RUN"):
        await Worker(chan).run_once()
    assert executed == []
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.FAILED.value
    assert chan.length() == 0


@pytest.mark.asyncio
async def test_worker_heal_persist_failure_requeues_when_failed_also_fails():
    executed: list[int] = []

    class _FailAll(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            raise RuntimeError("store-down")

    set_job_store(_FailAll())
    job = _skip_job("heal-requeue", executed)
    chan = Channel()
    await chan.send(job)
    with pytest.raises(JobRequeuedError):
        await Worker(chan).run_once()
    assert executed == []
    assert job.status == Status.SCHEDULED.value
    assert chan.length() == 1


@pytest.mark.asyncio
async def test_run_persist_skip_requeues_when_failed_also_skipped():
    executed: list[int] = []

    class _SkipRunAndFail(InMemoryJobStore):
        def put(self, record: JobRecord) -> bool:
            if record.status in (Status.IN_PROGRESS.value, Status.FAILED.value):
                return False
            return super().put(record)

    set_job_store(_SkipRunAndFail())
    job = _skip_job("run-skip-requeue", executed)
    assert job.save() is True
    chan = Channel()
    await chan.send(job)
    with pytest.raises(JobRequeuedError):
        await Worker(chan).run_once()
    assert executed == []
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.SCHEDULED.value
    assert chan.length() == 1


def test_force_failed_lifecycle_is_noop_when_already_failed():
    from pypepper.scheduler.worker import _force_failed_lifecycle

    job = Job(category="x", channel_id="already-failed")
    job.apply_event(events.INIT)
    job.apply_event(events.SCHEDULE)
    job.apply_event(events.RUN)
    job.apply_event(events.FAIL)
    _force_failed_lifecycle(job)
    assert job.status == Status.FAILED.value
    assert job._fsm.current() is not None
    assert job._fsm.current().value == Status.FAILED


@pytest.mark.asyncio
async def test_run_skip_when_durable_failed_does_not_execute():
    executed: list[int] = []
    job = _skip_job("failed-race", executed)
    assert job.save() is True
    seeded = replace(job.to_record(), status=Status.FAILED.value, updated="t-fail")
    assert get_job_store().put(seeded) is True
    chan = Channel()
    await chan.send(job)
    await Worker(chan).run_once()
    assert executed == []
    assert job.status == Status.FAILED.value


@pytest.mark.asyncio
async def test_run_skip_when_durable_cancelled_and_job_already_cancelled():
    executed: list[int] = []

    class _CancelDuringRunPut(InMemoryJobStore):
        job: Job | None = None

        def put(self, record: JobRecord) -> bool:
            if record.status == Status.IN_PROGRESS.value:
                assert self.job is not None
                self.job.apply_event(events.CANCEL)
                super().put(
                    JobRecord(
                        id=record.id,
                        category=record.category,
                        channel_id=record.channel_id,
                        status=Status.CANCELLED.value,
                        created=record.created,
                        updated=record.updated,
                        workflow_count=record.workflow_count,
                        version=record.version,
                    )
                )
                return False
            return super().put(record)

    store = _CancelDuringRunPut()
    set_job_store(store)
    job = _skip_job("cancel-local-and-durable", executed)
    store.job = job
    assert job.save() is True
    chan = Channel()
    await chan.send(job)
    await Worker(chan).run_once()
    assert executed == []
    assert job.is_cancelled()
    saved = Job.get_saved(job.id)
    assert saved is not None
    assert saved.status == Status.CANCELLED.value


@pytest.mark.asyncio
async def test_undeliverable_failed_persist_skip_still_raises_redelivery(monkeypatch):
    from pypepper.scheduler.job import JobRedeliveryError

    executed: list[int] = []
    job = _skip_job("undeliverable-skip", executed)
    assert job.save() is True
    chan = Channel(maxsize=1)
    await chan.send(job)

    original_restore = Job.restore_lifecycle
    saves = {"n": 0}

    def flaky_save(self):
        saves["n"] += 1
        if saves["n"] <= 2:
            raise RuntimeError("persist-fail")
        return False

    def restore_and_fill(self, state, status):
        original_restore(self, state, status)
        chan._queue.put_nowait("filler")

    monkeypatch.setattr(Job, "save", flaky_save)
    monkeypatch.setattr(Job, "restore_lifecycle", restore_and_fill)

    with pytest.raises(JobRedeliveryError, match="channel full") as ei:
        await Worker(chan).run_once()
    assert ei.value.reason == "full"
    assert ei.value.job is job
    assert executed == []
    assert job._fsm.current() is not None
    assert job._fsm.current().value == Status.FAILED


@pytest.mark.asyncio
async def test_async_scheduled_success_rollback_and_post_enqueue_error(monkeypatch):
    from pypepper.scheduler.job import ChannelStoppedError

    prev_store = get_job_store()
    set_job_store(InMemoryJobStore())
    chan_ok_id = "async-sched-ok-test"
    chan_stop_id = "async-sched-stop-test"
    chan_save_err_id = "async-sched-save-err-test"
    try:
        ran: list[str] = []
        wf = Workflow()
        wf.add_task(
            Task(
                channel_id=chan_ok_id,
                dag_id="d1",
                fingerprint="f1",
                name="t1",
                category="test",
                description="",
                tags=[],
                executor=CallableExecutor(lambda t, c: ran.append(t.name)),
            )
        )
        job = Job(category="test", channel_id=chan_ok_id)
        job.workflows.append(wf)

        with pytest.raises(
            RuntimeError, match=r"await job\.async_scheduled\(\).*await Channel\.send\(job\).*then job\.save\(\)"
        ):
            job.scheduled()
        assert job.status == Status.UNKNOWN.value

        await job.async_scheduled()
        assert job.status == Status.SCHEDULED.value
        saved = Job.get_saved(job.id)
        assert saved is not None
        assert saved.status == Status.SCHEDULED.value

        chan_ok = manager.available(chan_ok_id)
        chan_ok.request_stop()
        await Worker(chan_ok).run_forever()
        assert ran == ["t1"]
        done = Job.get_saved(job.id)
        assert done is not None
        assert done.status == Status.COMPLETED.value

        # Pre-enqueue rejection rolls back lifecycle with no store write.
        chan_stop = manager.available(chan_stop_id)
        chan_stop.request_stop()
        rejected_job = Job(category="test", channel_id=chan_stop_id)
        with pytest.raises(ChannelStoppedError):
            await rejected_job.async_scheduled()
        assert rejected_job.status == Status.UNKNOWN.value
        assert Job.get_saved(rejected_job.id) is None

        # Post-enqueue persist failure must not roll back committed enqueue.
        failing_job = Job(category="test", channel_id=chan_save_err_id)
        monkeypatch.setattr(failing_job, "save", lambda: (_ for _ in ()).throw(RuntimeError("db-down")))
        with pytest.raises(RuntimeError, match="db-down"):
            await failing_job.async_scheduled()
        assert failing_job.status == Status.SCHEDULED.value
        assert manager.available(chan_save_err_id).length() == 1
    finally:
        manager.remove(chan_ok_id)
        manager.remove(chan_stop_id)
        manager.remove(chan_save_err_id)
        set_job_store(prev_store)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "non_initial_status",
    [
        Status.IN_PROGRESS.value,
        Status.COMPLETED.value,
        Status.FAILED.value,
        Status.CANCELLED.value,
    ],
)
async def test_from_record_blocks_reschedule_of_non_initial_status(non_initial_status):
    prev_store = get_job_store()
    set_job_store(InMemoryJobStore())
    chan_id = f"from-rec-guard-{non_initial_status}"
    try:
        chan = manager.available(chan_id)
        rec = JobRecord(
            id=f"job-{non_initial_status}",
            category="cat",
            channel_id=chan_id,
            status=non_initial_status,
            created="2026-01-01T00:00:00Z",
            updated="2026-01-01T00:00:00Z",
            workflow_count=0,
            version=2,
        )
        rehydrated = Job.from_record(rec)
        with pytest.raises(RuntimeError, match="non-initial status"):
            await rehydrated.async_scheduled()
        assert rehydrated.status == Status.UNKNOWN.value
        assert chan.length() == 0

        err_holder: list[BaseException] = []

        def sync_call() -> None:
            try:
                rehydrated.scheduled()
            except BaseException as exc:
                err_holder.append(exc)

        await asyncio.to_thread(sync_call)
        assert len(err_holder) == 1
        assert isinstance(err_holder[0], RuntimeError)
        assert chan.length() == 0
    finally:
        manager.remove(chan_id)
        set_job_store(prev_store)


@pytest.mark.asyncio
async def test_from_record_allows_unknown_async_scheduled_and_manual_apply_event():
    prev_store = get_job_store()
    set_job_store(InMemoryJobStore())
    chan_id = "from-rec-unknown-ok"
    try:
        chan = manager.available(chan_id)
        rec = JobRecord(
            id="job-unknown-ok",
            category="cat",
            channel_id=chan_id,
            status=Status.UNKNOWN.value,
            created="2026-01-01T00:00:00Z",
            updated="2026-01-01T00:00:00Z",
            workflow_count=0,
            version=1,
        )
        rehydrated_unknown = Job.from_record(rec)
        await rehydrated_unknown.async_scheduled()
        assert rehydrated_unknown.status == Status.SCHEDULED.value
        assert chan.length() == 1

        # Rehydrating InProgress still blocks async_scheduled(), while manual apply_event remains usable.
        inprog_rec = replace(rec, id="job-inprog-manual", status=Status.IN_PROGRESS.value)
        rehydrated_manual = Job.from_record(inprog_rec)
        rehydrated_manual.apply_event(events.INIT)
        rehydrated_manual.apply_event(events.SCHEDULE)
        rehydrated_manual.apply_event(events.RUN)
        rehydrated_manual.apply_event(events.COMPLETE)
        assert rehydrated_manual.status == Status.COMPLETED.value
    finally:
        manager.remove(chan_id)
        set_job_store(prev_store)


@pytest.mark.asyncio
async def test_worker_terminal_save_false_refreshes_occ_and_raises_on_conflict():
    prev_store = get_job_store()
    store = InMemoryJobStore()
    set_job_store(store)
    try:

        def bump_version_during_work(task, ctx):
            cur = store.get(job.id)
            assert cur is not None
            assert store.put(
                JobRecord(
                    id=cur.id,
                    category=cur.category,
                    channel_id=cur.channel_id,
                    status=Status.IN_PROGRESS.value,
                    created=cur.created,
                    updated="2026-01-01T00:00:01Z",
                    workflow_count=cur.workflow_count,
                    version=cur.version,
                    payload=cur.payload,
                )
            )

        wf = Workflow()
        wf.add_task(
            Task(
                channel_id="worker-occ",
                dag_id="d",
                fingerprint="f",
                name="bump",
                category="test",
                description="",
                tags=[],
                executor=CallableExecutor(bump_version_during_work),
            )
        )
        job = Job(category="test", channel_id="worker-occ")
        job.workflows.append(wf)
        job.apply_event(events.INIT)
        job.apply_event(events.SCHEDULE)
        assert job.save() is True
        chan = Channel()
        assert await chan.send(job) == "ok"
        await Worker(chan).run_once()
        durable = store.get(job.id)
        assert durable is not None
        assert durable.status == Status.COMPLETED.value
        assert durable.version == 4
        assert job.version == 4

        # Conflict with a distinct durable terminal state must raise instead of swallowing False.
        def conflict_terminal_during_work(task, ctx):
            cur = store.get(job2.id)
            assert cur is not None
            assert store.put(
                JobRecord(
                    id=cur.id,
                    category=cur.category,
                    channel_id=cur.channel_id,
                    status=Status.FAILED.value,
                    created=cur.created,
                    updated="2026-01-01T00:00:02Z",
                    workflow_count=cur.workflow_count,
                    version=cur.version,
                    payload=cur.payload,
                )
            )

        wf2 = Workflow()
        wf2.add_task(
            Task(
                channel_id="worker-conflict",
                dag_id="d2",
                fingerprint="f2",
                name="conflict",
                category="test",
                description="",
                tags=[],
                executor=CallableExecutor(conflict_terminal_during_work),
            )
        )
        job2 = Job(category="test", channel_id="worker-conflict")
        job2.workflows.append(wf2)
        job2.apply_event(events.INIT)
        job2.apply_event(events.SCHEDULE)
        assert job2.save() is True
        chan2 = Channel()
        assert await chan2.send(job2) == "ok"
        with pytest.raises(RuntimeError, match="Completed persist skipped"):
            await Worker(chan2).run_once()
        assert job2.status == Status.COMPLETED.value
    finally:
        set_job_store(prev_store)


def test_dispatcher_new_processor_thread_safe_singleton():
    from concurrent.futures import ThreadPoolExecutor

    from pypepper.scheduler.job import dispatcher

    key = "concurrent-proc-key"
    dispatcher._processors.pop(key, None)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            procs = list(pool.map(lambda _: dispatcher._available_processor(key), range(32)))
        assert len({id(p) for p in procs}) == 1
    finally:
        dispatcher._processors.pop(key, None)
