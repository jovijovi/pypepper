"""Channel consumer that runs job workflows."""

from __future__ import annotations

import asyncio
from typing import NoReturn, cast

from pypepper.common.log import log
from pypepper.event.interfaces import IEvent
from pypepper.fsm.fsm import State
from pypepper.fsm.interfaces import IState
from pypepper.scheduler import events
from pypepper.scheduler.channel import SEND_FULL, SEND_OK, Channel
from pypepper.scheduler.job import (
    TERMINAL_STATUSES,
    Job,
    JobRedeliveryError,
    JobRequeuedError,
    persist_snapshot_with_occ_refresh,
)
from pypepper.scheduler.status import Status

_FOLLOW_WITHOUT_RUN = frozenset(
    {
        Status.IN_PROGRESS.value,
        Status.FAILED.value,
        Status.COMPLETED.value,
        Status.CANCELLED.value,
    }
)
_CANCEL_WORKFLOW_WAIT_TIMEOUT = 0.5


class _JobAlreadyCancelledError(RuntimeError):
    """Internal sentinel when local Cancelled lifecycle wins before Failed."""


def _follow_durable_status(job: Job, status: str) -> bool:
    """Sync local lifecycle to durable status unless local Cancelled beats non-terminal durable."""
    with job._lock:
        if job._current_status() == Status.CANCELLED.value and status not in TERMINAL_STATUSES:
            return False
        job._fsm.restore(State(Status(status)))
        job.status = status
        return True


def _sync_cancelled_locked(job: Job) -> None:
    """Apply ``CANCEL`` under ``job._lock`` unless already Cancelled."""
    with job._lock:
        if job._current_status() != Status.CANCELLED.value:
            job.apply_event(events.CANCEL)
            job._cancel_event.set()
            job.share_cancel_event()


def _restore_pre_run_unless_cancelled(job: Job, prev_state: IState | None, prev_status: str) -> bool:
    """Restore pre-RUN lifecycle under ``job._lock``; return False if Cancelled won."""
    with job._lock:
        if job._current_status() == Status.CANCELLED.value:
            return False
        job.restore_lifecycle(prev_state, prev_status)
        return True


def _force_failed_lifecycle(job: Job) -> None:
    """Move the FSM to Failed unless already Failed or Cancelled."""
    with job._lock:
        current = job._current_status()
        if current == Status.FAILED.value:
            return
        if current == Status.CANCELLED.value:
            raise _JobAlreadyCancelledError(f"Job already cancelled: id={job.id}")
        try:
            job.apply_event(events.FAIL)
        except Exception:
            job._fsm.restore(State(Status.FAILED))
            job.status = Status.FAILED.value


def _persist_failed_snapshot(job: Job) -> None:
    """Prefer a Failed snapshot, refreshing stale OCC version when needed."""
    _force_failed_lifecycle(job)
    persist_snapshot_with_occ_refresh(job)


def _mark_undeliverable_failed(job: Job) -> None:
    """Persist Failed when re-enqueue is impossible, unless Cancelled won concurrently."""
    try:
        _force_failed_lifecycle(job)
    except _JobAlreadyCancelledError:
        _ensure_cancelled_persisted_logged(job)
        return
    try:
        persist_snapshot_with_occ_refresh(job)
    except Exception as exc:
        log.error(f"Job undeliverable Failed persist failed: id={job.id}: {exc}")


def _transition_and_save_terminal(job: Job, event: IEvent) -> bool:
    """
    Atomically guard against cancel, apply a terminal FSM event (COMPLETE / FAIL), and persist.

    Cancel is applied by ``Job.cancel()``, not here. Work (or failure) has already
    happened: keep the terminal FSM state even if persistence fails. Returns ``False``
    if ``Cancelled`` already won before ``event`` could be applied (after retrying
    Cancelled persistence). Returns ``True`` when the terminal state is persisted.
    """
    with job._lock:
        if job._current_status() == Status.CANCELLED.value:
            cancelled_first = True
        else:
            cancelled_first = False
            job.apply_event(event)
    if cancelled_first:
        _ensure_cancelled_persisted(job)
        return False
    persist_snapshot_with_occ_refresh(job)
    return True


def _ensure_cancelled_persisted(job: Job) -> None:
    """Retry Cancelled snapshot if FSM is cancelled but the store lags."""
    saved = Job.get_saved(job.id)
    if saved is not None and saved.status == Status.CANCELLED.value:
        return
    persist_snapshot_with_occ_refresh(job)


def _ensure_cancelled_persisted_logged(job: Job, *, cause: BaseException | None = None) -> None:
    """Like ``_ensure_cancelled_persisted``, with operator log on persist failure."""
    try:
        _ensure_cancelled_persisted(job)
    except Exception as save_exc:
        log.error(f"Job cancelled but Cancelled persist failed: id={job.id}; retry job.save only: {save_exc}")
        if cause is not None:
            raise save_exc from cause
        raise


def _consume_task_exception(task: asyncio.Task[object]) -> None:
    if not task.cancelled():
        task.exception()


def _cancel_job_on_external_cancel(job: Job) -> None:
    """Cancel non-terminal jobs atomically on external Worker cancellation and persist."""
    try:
        with job._lock:
            current = job._current_status()
            already_cancelled = current == Status.CANCELLED.value
            if not already_cancelled and current not in (Status.COMPLETED.value, Status.FAILED.value):
                job.apply_event(events.CANCEL)
                job._cancel_event.set()
                job.share_cancel_event()
        if already_cancelled:
            _ensure_cancelled_persisted_logged(job)
        else:
            persist_snapshot_with_occ_refresh(job)
    except Exception as exc:
        log.error(f"Job external cancel compensation failed: id={job.id}: {exc}")


class Worker:
    """Consume jobs from a channel and run their workflows."""

    def __init__(self, channel: Channel) -> None:
        self.channel = channel

    async def run_once(self) -> Job | None:
        raw = await self.channel.receive()
        if raw is None:
            return None
        job = cast(Job, raw)
        await self._process(job)
        return job

    async def run_forever(self) -> None:
        stopped_redelivery: JobRedeliveryError | None = None
        while True:
            try:
                job = await self.run_once()
            except JobRequeuedError as e:
                # Job is back on the channel; re-raise so supervisors see failure
                # (do not continue into a persist-failure busy-spin).
                log.error(f"Worker run_forever stopping after re-enqueue: {e!r}")
                raise
            except JobRedeliveryError as e:
                # Full: stop immediately. Stopped: finish draining leftovers, then
                # re-raise outside this handler so supervisors still see non-success
                # (the unrestored job is not on the channel).
                if e.reason == "stopped":
                    log.error(
                        f"Worker run_forever drain continues after redelivery "
                        f"(channel stopped; job not on channel): {e!r}"
                    )
                    if stopped_redelivery is None:
                        stopped_redelivery = e
                    continue
                raise
            except Exception as e:
                # Intentional behavior change vs raise-and-exit: log and continue.
                # Continue-on-error does not redeliver by itself; RUN-start restore
                # paths re-enqueue inside ``_process`` when possible.
                log.error(f"Worker run_forever job error (continuing): {e!r}")
                continue

            if job is None:
                if stopped_redelivery is not None:
                    raise stopped_redelivery
                return

    async def _requeue_after_run_restore(self, job: Job, save_exc: BaseException) -> NoReturn:
        """Re-enqueue after pre-RUN restore, or persist Failed and raise. Never returns normally."""
        result = await self.channel.send(job)
        if result == SEND_OK:
            log.error(f"Job re-enqueued after RUN persist restore: id={job.id}")
            raise JobRequeuedError(
                f"Job re-enqueued after RUN persist restore: id={job.id}, channel_id={job.channel_id}"
            ) from save_exc
        reason = "full" if result == SEND_FULL else "stopped"
        await asyncio.to_thread(_mark_undeliverable_failed, job)
        raise JobRedeliveryError(
            f"Job RUN persist restore could not re-enqueue "
            f"(channel {reason}): id={job.id}, channel_id={job.channel_id}",
            reason=reason,
            job=job,
        ) from save_exc

    async def _fail_or_restore_after_run_persist(
        self,
        job: Job,
        prev_state: IState | None,
        prev_status: str,
        save_exc: BaseException,
    ) -> None:
        try:
            await asyncio.to_thread(_persist_failed_snapshot, job)
        except Exception as fail_save_exc:
            if not _restore_pre_run_unless_cancelled(job, prev_state, prev_status):
                try:
                    await asyncio.to_thread(_ensure_cancelled_persisted, job)
                except Exception as cancel_save_exc:
                    log.error(
                        f"Job RUN persist failed: id={job.id}, error={save_exc}; "
                        f"cancel won but Cancelled persist failed: {cancel_save_exc}"
                    )
                    raise cancel_save_exc from save_exc
                log.error(
                    f"Job RUN persist failed: id={job.id}, error={save_exc}; "
                    f"cancel already applied (skip restore): {fail_save_exc}"
                )
                raise save_exc from fail_save_exc
            log.error(
                f"Job RUN persist failed: id={job.id}, error={save_exc}; FAIL persist also failed: {fail_save_exc}"
            )
            await self._requeue_after_run_restore(job, save_exc)
        log.error(
            f"Job RUN persist failed: id={job.id}, error={save_exc}; persisted Failed instead (do not re-run workflows)"
        )
        raise save_exc

    async def _compensate_external_cancel(
        self,
        job: Job,
        inflight_wf_task: asyncio.Task[object] | None = None,
    ) -> None:
        """Transition non-terminal jobs to Cancelled, notify tasks, and bounded-join workflow thread."""
        await asyncio.shield(asyncio.to_thread(_cancel_job_on_external_cancel, job))
        if inflight_wf_task is not None and not inflight_wf_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(inflight_wf_task), timeout=_CANCEL_WORKFLOW_WAIT_TIMEOUT)
            except TimeoutError:
                log.warn(
                    f"Timed out waiting {_CANCEL_WORKFLOW_WAIT_TIMEOUT}s for cancelled workflow thread: id={job.id}"
                )
            except Exception as exc:
                log.debug(f"Cancelled workflow thread exited with error (ignored): id={job.id}, error={exc}")

    async def _process(self, job: Job) -> None:
        with job._lock:
            if job._current_status() == Status.CANCELLED.value:
                already_cancelled = True
            else:
                already_cancelled = False
                prev_state = job._fsm.current()
                prev_status = job.status
        if already_cancelled:
            log.info(f"Job already cancelled, skip: id={job.id}")
            await asyncio.to_thread(_ensure_cancelled_persisted_logged, job)
            return

        inflight_wf_task: asyncio.Task[object] | None = None
        try:
            try:
                existing = await asyncio.to_thread(Job.get_saved, job.id)
                if existing is None:
                    healed = await asyncio.to_thread(job.save)
                    if not healed and await asyncio.to_thread(Job.get_saved, job.id) is None:
                        raise RuntimeError(f"Job Scheduled persist failed before RUN: id={job.id}")
            except Exception as heal_exc:
                log.error(f"Job missing Scheduled snapshot before RUN: id={job.id}, error={heal_exc}")
                await self._fail_or_restore_after_run_persist(job, prev_state, prev_status, heal_exc)
                return

            with job._lock:
                if job._current_status() == Status.CANCELLED.value:
                    cancelled_before_run = True
                else:
                    cancelled_before_run = False
                    job.apply_event(events.RUN)
            if cancelled_before_run:
                log.info(f"Job cancelled before RUN, skip: id={job.id}")
                await asyncio.to_thread(_ensure_cancelled_persisted_logged, job)
                return

            try:
                applied = await asyncio.to_thread(job.save)
            except Exception as save_exc:
                await self._fail_or_restore_after_run_persist(job, prev_state, prev_status, save_exc)
                return

            if not applied:
                durable = await asyncio.to_thread(Job.get_saved, job.id)
                durable_status = None if durable is None else durable.status
                if durable_status == Status.CANCELLED.value:
                    _sync_cancelled_locked(job)
                    await asyncio.to_thread(_ensure_cancelled_persisted_logged, job)
                    return
                if durable is not None and durable_status in _FOLLOW_WITHOUT_RUN:
                    followed = _follow_durable_status(job, durable_status)
                    if not followed:
                        log.info(f"Job cancelled before following durable {durable_status}: id={job.id}")
                        await asyncio.to_thread(_ensure_cancelled_persisted_logged, job)
                        return
                    log.info(f"Job RUN snapshot skipped; following durable {durable_status}: id={job.id}")
                    return
                await self._fail_or_restore_after_run_persist(
                    job,
                    prev_state,
                    prev_status,
                    RuntimeError(f"Job RUN persist skipped: id={job.id}, durable={durable_status}"),
                )
                return

            try:
                workflows = getattr(job, "workflows", None) or []
                job.share_cancel_event()
                for workflow in workflows:
                    if job.is_cancelled():
                        log.info(f"Job cancelled between workflows: id={job.id}")
                        await asyncio.to_thread(_ensure_cancelled_persisted_logged, job)
                        return
                    # Workflow.run is sync; shield inner Task so outer cancel cannot sever joinability.
                    inflight_wf_task = asyncio.create_task(asyncio.to_thread(workflow.run))
                    inflight_wf_task.add_done_callback(_consume_task_exception)
                    await asyncio.shield(inflight_wf_task)
                    inflight_wf_task = None
            except Exception as e:
                inflight_wf_task = None
                if job.is_cancelled():
                    log.info(f"Job cancelled (workflow error ignored): id={job.id}, error={e}")
                    await asyncio.to_thread(_ensure_cancelled_persisted_logged, job, cause=e)
                    return
                try:
                    applied_terminal = await asyncio.to_thread(_transition_and_save_terminal, job, events.FAIL)
                except Exception as save_exc:
                    if job.is_cancelled():
                        log.error(
                            f"Job cancelled but Cancelled persist failed: id={job.id}; retry job.save only: {save_exc}"
                        )
                        raise save_exc from e
                    log.error(
                        f"Job failed: id={job.id}, error={e}; "
                        f"terminal persist also failed (retry job.save only): {save_exc}"
                    )
                    raise e from save_exc
                if not applied_terminal:
                    log.info(f"Job cancelled (workflow error ignored): id={job.id}, error={e}")
                    return
                log.error(f"Job failed: id={job.id}, error={e}")
                raise

            try:
                applied_terminal = await asyncio.to_thread(_transition_and_save_terminal, job, events.COMPLETE)
            except Exception as save_exc:
                if job.is_cancelled():
                    log.error(
                        f"Job cancelled but Cancelled persist failed: id={job.id}; retry job.save only: {save_exc}"
                    )
                else:
                    log.error(
                        f"Job completed but terminal persist failed: id={job.id}; "
                        f"retry job.save only (do not re-run workflows): {save_exc}"
                    )
                raise
            if not applied_terminal:
                log.info(f"Job cancelled before complete: id={job.id}")
                return
            log.info(f"Job completed: id={job.id}")
        except asyncio.CancelledError:
            await self._compensate_external_cancel(job, inflight_wf_task)
            raise
