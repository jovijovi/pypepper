"""Job model, processor, and dispatcher."""

from __future__ import annotations

import asyncio
from abc import ABCMeta, abstractmethod
from collections.abc import Callable, MutableMapping
from threading import Event, Lock, RLock
from typing import Any

from pypepper.common.context import Context
from pypepper.common.log import log
from pypepper.common.utils import uuid
from pypepper.common.utils.time import get_utc_datetime
from pypepper.event.interfaces import IEvent
from pypepper.fsm.interfaces import IState
from pypepper.scheduler import events
from pypepper.scheduler.base import CANCEL_EVENT_KEY, IBase
from pypepper.scheduler.channel import SEND_OK, SEND_STOPPED, Channel, manager
from pypepper.scheduler.status import Status
from pypepper.scheduler.store import JobRecord, get_job_store
from pypepper.scheduler.store.lifecycle import put_applies
from pypepper.scheduler.workflow import Workflow

_DISPATCH_SAVE_ATTEMPTS = 3

_RESCHEDULABLE_SOURCE_STATUSES = frozenset(
    {
        Status.UNKNOWN.value,
        Status.SCHEDULED.value,
    }
)

TERMINAL_STATUSES = frozenset(
    {
        Status.COMPLETED.value,
        Status.FAILED.value,
        Status.CANCELLED.value,
    }
)


def persist_snapshot_with_occ_refresh(job: Job, *, max_attempts: int = _DISPATCH_SAVE_ATTEMPTS) -> bool:
    """
    Persist ``job`` with bounded OCC version refresh when ``save()`` is skipped.

    Returns ``True`` if ``save()`` succeeded, or if the durable store already
    holds the job's desired lifecycle status (in which case ``job.version``,
    ``job.updated``, and ``job._persisted`` are synced to that durable snapshot).
    Otherwise retries using the durable ``version`` without mutating ``job``
    until ``store.put()`` returns ``True``, raising ``RuntimeError`` on
    terminal conflict or unrecoverable skips.
    """
    attempts = max(1, max_attempts)
    durable_status: str | None = None
    retry_version: int | None = None
    retry_persisted = False

    for attempt in range(attempts):
        desired_status = job._current_status()
        use_override = retry_version is not None and type(job).save is Job.save and "save" not in job.__dict__
        if use_override:
            applied = job._save_snapshot(expected_version=retry_version, expected_persisted=True)
        else:
            applied = job.save()
        if applied:
            return True

        durable = Job.get_saved(job.id)
        if durable is None:
            durable_status = None
            continue

        durable_status = durable.status
        if durable.status == desired_status:
            with job._lock:
                if job._current_status() == durable.status:
                    job.version = durable.version
                    job.updated = durable.updated
                    job._persisted = True
            return True

        if not put_applies(durable.status, desired_status):
            break

        if attempt + 1 >= attempts:
            break

        current_version = job.version if retry_version is None else retry_version
        current_persisted = job._persisted if retry_version is None else retry_persisted
        if current_version == durable.version and current_persisted:
            break

        retry_version = durable.version
        retry_persisted = True

    raise RuntimeError(
        f"Job {job._current_status()} persist skipped: id={job.id}, version={job.version}, durable={durable_status}"
    )


class ChannelEnqueueError(RuntimeError):
    """Enqueue rejected before the job lands on the channel (safe to roll back)."""


class ChannelFullError(ChannelEnqueueError):
    """Bounded channel capacity rejection (pre-execution; safe to roll back)."""


class ChannelStoppedError(ChannelEnqueueError):
    """
    Channel was stopped; enqueue rejected (pre-execution; safe to roll back).

    Sibling of :class:`ChannelFullError` (not a subclass): catch this before treating
    :class:`ChannelFullError` as retryable backpressure. Prefer catching
    :class:`ChannelEnqueueError` for any pre-landing rejection.
    """


class JobRedeliveryError(RuntimeError):
    """
    Dequeued job could not be returned to the channel after a RUN-start restore
    (channel full or stopped). ``Worker.run_forever`` re-raises. When ``reason`` is
    ``stopped``, leftover queued jobs are drained first; ``full`` stops immediately.
    ``job`` is the unrestored instance (not on the channel).
    """

    def __init__(self, message: str, *, reason: str, job: Job | None = None) -> None:
        super().__init__(message)
        if reason not in ("full", "stopped"):
            raise ValueError(f"JobRedeliveryError.reason must be 'full' or 'stopped', got {reason!r}")
        self.reason = reason
        self.job = job


class JobRequeuedError(RuntimeError):
    """
    Job was restored and put back on the channel after RUN-start persist failure.

    ``Worker.run_forever`` re-raises (does not continue) so supervisors see a non-success
    exit and avoid persist-failure busy-spin; the job remains queued for a later consumer.
    """


def _raise_if_transition_failed(resp_error: object) -> None:
    if resp_error is None:
        return
    if isinstance(resp_error, BaseException):
        raise resp_error
    raise RuntimeError(str(resp_error))


class Processor:
    def run(self, job: Job, chan: Channel, *, on_enqueued: Callable[[], None] | None = None) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self.async_run(job, chan, on_enqueued=on_enqueued))
            return
        raise RuntimeError(
            "Processor.run / Job.scheduled() must be called from a sync context "
            "(no running event loop); from async code use await job.async_scheduled() "
            "(or apply INIT→SCHEDULE, await Channel.send(job) (returns ok/full/stopped), "
            "then job.save()), and consume with Worker"
        )

    @staticmethod
    async def async_run(
        job: Job,
        chan: Channel,
        *,
        on_enqueued: Callable[[], None] | None = None,
    ) -> None:
        if on_enqueued is not None and type(chan).send is Channel.send:
            committed = False

            def _commit_once() -> None:
                nonlocal committed
                if not committed:
                    committed = True
                    on_enqueued()

            result = await chan._send_with_commit(job, on_committed=_commit_once)
            if result == SEND_STOPPED:
                raise ChannelStoppedError(f"channel stopped: channel_id={job.channel_id}, job_id={job.id}")
            if result != SEND_OK:
                raise ChannelFullError(f"channel full: channel_id={job.channel_id}, job_id={job.id}")
            _commit_once()
        else:
            result = await chan.send(job)
            if result == SEND_STOPPED:
                raise ChannelStoppedError(f"channel stopped: channel_id={job.channel_id}, job_id={job.id}")
            if result != SEND_OK:
                raise ChannelFullError(f"channel full: channel_id={job.channel_id}, job_id={job.id}")
            # Job is on the channel: callers must not roll back schedule/store after this.
            if on_enqueued is not None:
                on_enqueued()
        log.debug(f"Job enqueued: id={job.id}, channel_length={chan.length()}")


class Dispatcher:
    _instance: Dispatcher | None = None
    _init_lock = Lock()
    _lock: Lock
    _processors: MutableMapping[str, Processor]

    def __new__(cls) -> Dispatcher:
        with cls._init_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._lock = Lock()
                inst._processors = {}
                cls._instance = inst
            return cls._instance

    def __init__(self) -> None:
        pass

    def _put_processor(self, key: str, processor: Processor) -> None:
        if not key:
            raise ValueError("invalid key")
        if processor is None:
            raise ValueError("invalid processor")

        with self._lock:
            self._processors[key] = processor

    def _get_processor(self, key: str) -> Processor | None:
        if not key:
            raise ValueError("invalid key")

        with self._lock:
            if len(self._processors) == 0:
                return None

            return self._processors.get(key)

    def _new_processor(self, key: str) -> Processor:
        if not key:
            raise ValueError("invalid key")

        with self._lock:
            processor = self._processors.get(key)
            if processor is None:
                processor = Processor()
                self._processors[key] = processor
            return processor

    def _available_processor(self, key: str) -> Processor:
        return self._new_processor(key)

    @staticmethod
    def _prepare_dispatch(job: Job) -> tuple[IState | None, str]:
        with job._lock:
            job._check_reschedulable_locked()
            prev_state = job._fsm.current()
            prev_status = job.status
            try:
                job.apply_event(events.INIT)
                job.apply_event(events.SCHEDULE)
            except Exception as exc:
                job.restore_lifecycle(prev_state, prev_status)
                log.error(f"Job schedule failed: id={job.id}, error={exc}")
                raise
            return prev_state, prev_status

    @staticmethod
    def _persist_scheduled_with_retries(job: Job) -> None:
        last_save_exc: Exception | None = None
        applied = False
        for _attempt in range(_DISPATCH_SAVE_ATTEMPTS):
            try:
                if job.save():
                    applied = True
                    last_save_exc = None
                    break
            except Exception as save_exc:
                last_save_exc = save_exc
        if not applied:
            if last_save_exc is not None:
                raise last_save_exc
            raise RuntimeError(f"Job Scheduled persist skipped after enqueue: id={job.id}, channel_id={job.channel_id}")

    @staticmethod
    def _handle_enqueue_error(
        job: Job,
        prev_state: IState | None,
        prev_status: str,
        enqueued: bool,
        enqueue_exc: BaseException,
    ) -> None:
        if enqueued:
            log.error(
                f"Job post-enqueue error (committed; job may still run): id={job.id}, "
                f"channel_id={job.channel_id}, error={enqueue_exc}"
            )
            return
        job.restore_lifecycle(prev_state, prev_status)
        log.error(f"Job enqueue failed: id={job.id}, channel_id={job.channel_id}, error={enqueue_exc}")

    def dispatch(self, job: Job) -> None:
        # Pre-channel apply/enqueue failure must roll back so retry can re-enter.
        # Persist Scheduled only after a successful send so enqueue failure cannot
        # leave a store row (no cleanup delete / ghost).
        prev_state, prev_status = self._prepare_dispatch(job)
        job.log()

        # Setup + enqueue: roll back only if the job never landed on the channel.
        # After successful send, persist Scheduled; exceptions are committed-enqueue
        # plus secondary failure (including a failed save after send).
        enqueued = False

        def _mark_enqueued() -> None:
            nonlocal enqueued
            enqueued = True

        try:
            chan = manager.available(job.channel_id)
            processor = self._available_processor(job.channel_id)
            processor.run(job, chan, on_enqueued=_mark_enqueued)
            self._persist_scheduled_with_retries(job)
        except Exception as enqueue_exc:
            self._handle_enqueue_error(job, prev_state, prev_status, enqueued, enqueue_exc)
            raise

    async def async_dispatch(self, job: Job) -> None:
        """Async counterpart to :meth:`dispatch` safe to call inside a running event loop."""
        prev_state, prev_status = self._prepare_dispatch(job)
        job.log()

        enqueued = False

        def _mark_enqueued() -> None:
            nonlocal enqueued
            enqueued = True

        try:
            chan = manager.available(job.channel_id)
            processor = self._available_processor(job.channel_id)
            await processor.async_run(job, chan, on_enqueued=_mark_enqueued)
            await asyncio.to_thread(self._persist_scheduled_with_retries, job)
        except (Exception, asyncio.CancelledError) as enqueue_exc:
            self._handle_enqueue_error(job, prev_state, prev_status, enqueued, enqueue_exc)
            raise


dispatcher = Dispatcher()


class IJob(IBase, metaclass=ABCMeta):
    workflows: list[Workflow]

    @abstractmethod
    def save(self) -> bool:
        pass

    @abstractmethod
    def log(self) -> None:
        pass

    @abstractmethod
    def scheduled(self) -> None:
        pass

    async def async_scheduled(self) -> None:
        """Schedule and enqueue this job asynchronously from a running event loop."""
        raise NotImplementedError

    @abstractmethod
    def cancel(self) -> None:
        pass

    @abstractmethod
    def is_cancelled(self) -> bool:
        pass


class Job(IJob):
    def __init__(self, category: str | None = None, channel_id: str = "default") -> None:
        now = get_utc_datetime()
        self.id = uuid.new_uuid()
        self.category: str | None = category
        self.channel_id = channel_id
        self.context = Context(context_id=uuid.new_uuid())
        self.workflows: list[Workflow] = []
        self._fsm = events.build_scheduler_fsm()
        self.status: str = Status.UNKNOWN.value
        self.created: str = now
        self.updated: str = now
        self.version: int = 1
        self._lock = RLock()
        self._persisted: bool = False
        self._source_status: str | None = None
        self._cancel_event = Event()
        self.context.with_value(CANCEL_EVENT_KEY, self._cancel_event)

    def _check_reschedulable_locked(self) -> None:
        if self._source_status is not None and self._source_status not in _RESCHEDULABLE_SOURCE_STATUSES:
            raise RuntimeError(
                f"Cannot reschedule rehydrated job from non-initial status={self._source_status!r}: id={self.id}"
            )

    def share_cancel_event(self) -> None:
        """Put this job's cancel Event on every task context (same object ``execute`` receives)."""
        with self._lock:
            token = self._cancel_event
            self.context.with_value(CANCEL_EVENT_KEY, token)
            for workflow in self.workflows:
                for task in workflow.tasks:
                    task.context.with_value(CANCEL_EVENT_KEY, token)

    def _current_status(self) -> str:
        with self._lock:
            current = self._fsm.current()
        if current is None:
            return Status.UNKNOWN.value
        value = current.value
        if isinstance(value, Status):
            return value.value
        return str(value)

    def is_cancelled(self) -> bool:
        return self._current_status() == Status.CANCELLED.value

    def restore_lifecycle(self, state: IState | None, status: str) -> None:
        """Restore FSM/`status` after schedule/enqueue failure or RUN-start persist failure."""
        with self._lock:
            self._fsm.restore(state)
            self.status = status

    def apply_event(self, event: IEvent) -> None:
        """Apply an FSM event or raise if the transition is invalid."""
        with self._lock:
            resp = self._fsm.on(event)
            _raise_if_transition_failed(resp.error)
            self.status = self._current_status()

    def cancel(self) -> None:
        """
        Cancel a Scheduled or InProgress job and persist Cancelled.

        Validates and applies ``CANCEL`` before setting the cancel Event so an invalid
        transition never pollutes the cancel token. Refreshes stale OCC versions on
        ``save() == False``; raises on terminal conflict or persistent skip while
        keeping Cancelled FSM (retry ``job.save()`` only).
        """
        with self._lock:
            self.apply_event(events.CANCEL)
            self._cancel_event.set()
            self.share_cancel_event()
        persist_snapshot_with_occ_refresh(self)

    def to_record(self) -> JobRecord:
        """Authoritative lifecycle snapshot from the FSM (may lead durable ``status``)."""
        with self._lock:
            return JobRecord(
                id=self.id,
                category=self.category,
                channel_id=self.channel_id,
                status=self._current_status(),
                created=self.created,
                updated=self.updated,
                workflow_count=len(self.workflows),
                version=self.version,
                payload=self._workflows_payload(),
            )

    def _workflows_payload(self) -> dict[str, Any] | None:
        if not self.workflows:
            return None
        workflows_out: list[dict[str, Any]] = []
        for workflow in self.workflows:
            tasks_out: list[dict[str, Any]] = []
            for task in workflow.tasks:
                if not task.executor_id:
                    return None
                tasks_out.append(
                    {
                        "id": task.id,
                        "channel_id": task.channel_id,
                        "dag_id": task.dag_id,
                        "fingerprint": task.fingerprint,
                        "name": task.name,
                        "category": task.category,
                        "description": task.description,
                        "tags": [{"key": tag.key, "value": tag.value} for tag in task.tags],
                        "executor_id": task.executor_id,
                        "round_timeout": task.round_timeout,
                        "round_timeout_join": task.round_timeout_join,
                        "round_times": task.round_times,
                        "version": task.version,
                        "retry_count": task.retry_count,
                        "retry_delay": task.retry_delay,
                        "retry_until_completed": task.retry_until_completed,
                        "retry_until_max": task.retry_until_max,
                        "optional": task.optional,
                    }
                )
            workflows_out.append({"tasks": tasks_out})
        return {"workflows": workflows_out}

    @staticmethod
    def _workflows_from_payload(payload: dict[str, Any]) -> list[Workflow]:
        from pypepper.scheduler.executor import executor_registry
        from pypepper.scheduler.tag import Tag
        from pypepper.scheduler.task import Task
        from pypepper.scheduler.workflow import Workflow

        workflows: list[Workflow] = []
        for wf_spec in payload.get("workflows") or []:
            workflow = Workflow()
            for spec in wf_spec.get("tasks") or []:
                executor_id = spec.get("executor_id")
                if not executor_id:
                    raise ValueError("payload task missing executor_id")
                tags = [Tag(key=str(t.get("key", "")), value=str(t.get("value", ""))) for t in spec.get("tags") or []]
                task = Task(
                    channel_id=str(spec["channel_id"]),
                    dag_id=str(spec["dag_id"]),
                    fingerprint=str(spec["fingerprint"]),
                    name=str(spec["name"]),
                    category=str(spec["category"]),
                    description=str(spec.get("description") or ""),
                    tags=tags,
                    executor=executor_registry.resolve(str(executor_id)),
                    round_timeout=int(spec.get("round_timeout") or 0),
                    round_timeout_join=int(spec.get("round_timeout_join") or 0),
                    round_times=int(spec.get("round_times") or 1),
                    version=int(spec.get("version") or 1),
                    retry_count=int(spec.get("retry_count") or 0),
                    retry_delay=int(spec.get("retry_delay") or 0),
                    retry_until_completed=bool(spec.get("retry_until_completed") or False),
                    retry_until_max=int(spec.get("retry_until_max") or 1000),
                    optional=bool(spec.get("optional") or False),
                    executor_id=str(executor_id),
                )
                if spec.get("id"):
                    task.id = str(spec["id"])
                workflow.add_task(task)
            workflows.append(workflow)
        return workflows

    @classmethod
    def from_record(cls, record: JobRecord) -> Job:
        """
        Rebuild a Job from a store snapshot. Requires registered ``executor_id``s when payload is set.

        Leaves the FSM at Unknown (does not restore ``record.status``) so ``scheduled()`` or
        ``async_scheduled()`` can run again for initial/Scheduled snapshots. Rehydrating
        ``InProgress`` or terminal snapshots records ``_source_status`` and blocks
        ``scheduled()`` / ``async_scheduled()``.
        """
        job = cls(category=record.category, channel_id=record.channel_id)
        job.id = record.id
        job.created = record.created
        job.updated = record.updated
        job.version = record.version
        job._persisted = True
        job._source_status = record.status
        if record.payload:
            job.workflows = cls._workflows_from_payload(record.payload)
        return job

    def save(self) -> bool:
        return self._save_snapshot()

    def _save_snapshot(
        self,
        *,
        expected_version: int | None = None,
        expected_persisted: bool | None = None,
    ) -> bool:
        from pypepper.common.config import config as app_config
        from pypepper.scheduler.store.memory import InMemoryJobStore

        store = get_job_store()
        app_config.ensure_scheduler_job_store_applied(using_default_memory_store=isinstance(store, InMemoryJobStore))
        with self._lock:
            status = self._current_status()
            updated = get_utc_datetime()
            base_version = self.version if expected_version is None else expected_version
            was_persisted = self._persisted if expected_persisted is None else expected_persisted
            local_version_at_read = self.version
            record = JobRecord(
                id=self.id,
                category=self.category,
                channel_id=self.channel_id,
                status=status,
                created=self.created,
                updated=updated,
                workflow_count=len(self.workflows),
                version=base_version,
                payload=self._workflows_payload(),
            )

        # Never hold self._lock across external store network/disk I/O.
        applied = store.put(record)
        if not applied:
            log.debug(f"Job save skipped stale snapshot: id={self.id}, attempted={status}, version={base_version}")
            return False

        next_version: int | None = None
        mark_persisted = was_persisted
        if was_persisted:
            # Subsequent OCC update against an existing row deterministically increments version.
            next_version = base_version + 1
        else:
            durable = store.get(self.id)
            if durable is not None:
                next_version = durable.version
                mark_persisted = True

        with self._lock:
            if self.version == local_version_at_read:
                if next_version is not None:
                    self.version = next_version
                if mark_persisted:
                    self._persisted = True
                self.updated = updated

        log.debug(f"Job saved: id={self.id}, channel_id={self.channel_id}, status={status}")
        return True

    @staticmethod
    def get_saved(job_id: str) -> JobRecord | None:
        from pypepper.common.config import config as app_config
        from pypepper.scheduler.store.memory import InMemoryJobStore

        app_config.ensure_scheduler_job_store_applied(
            using_default_memory_store=isinstance(get_job_store(), InMemoryJobStore)
        )
        return get_job_store().get(job_id)

    def log(self) -> None:
        log.info(f"Job scheduled: id={self.id}, category={self.category}")

    def scheduled(self) -> None:
        dispatcher.dispatch(self)

    async def async_scheduled(self) -> None:
        """Schedule and enqueue this job asynchronously from a running event loop."""
        await dispatcher.async_dispatch(self)
