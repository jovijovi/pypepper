"""Sequential workflow runner over tasks."""

from __future__ import annotations

import atexit
import time
from abc import ABCMeta
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from threading import Condition, Event, Lock, Thread
from typing import Any, cast

from pypepper.common.log import log
from pypepper.scheduler.base import CANCEL_EVENT_KEY, IBase
from pypepper.scheduler.task import Task

__all__ = ["IWorkflow", "Workflow", "clear_inflight_for_tests", "shutdown_soft_timeout_pool"]

# Cap concurrent round_timeout executes in-process. The work queue remains
# unbounded: further work queues (``submit`` itself does not block); short
# ``result(timeout=T)`` may fire before the task starts. Queued Futures that
# time out before start are cancelled when possible. Started work is joined
# before retry or return (no overlap / leftover execute). Cross-job contention
# is possible under saturation.
_SOFT_TIMEOUT_MAX_WORKERS = 32
_pool_lock = Lock()
_soft_timeout_pool_ref: ThreadPoolExecutor | None = None
_inflight_lock = Lock()
_inflight: dict[str, Future[object | None]] = {}


class _DaemonThreadPoolExecutor(ThreadPoolExecutor):
    """ThreadPoolExecutor running daemon worker threads via public Future APIs."""

    def __init__(self, max_workers: int, thread_name_prefix: str = "pypepper-wf") -> None:
        super().__init__(max_workers=max_workers, thread_name_prefix=thread_name_prefix)
        self._state_lock = Lock()
        self._work_cv = Condition(self._state_lock)
        self._pending: deque[tuple[Future[Any], Callable[..., Any], tuple[Any, ...], dict[str, Any]]] = deque()
        self._daemon_threads: set[Thread] = set()
        self._idle_workers = 0
        self._closed = False

    def _worker_loop(self) -> None:
        while True:
            with self._state_lock:
                while not self._pending:
                    if self._closed:
                        return
                    self._idle_workers += 1
                    try:
                        self._work_cv.wait()
                    finally:
                        self._idle_workers -= 1
                future, fn, args, kwargs = self._pending.popleft()

            if not future.set_running_or_notify_cancel():
                continue
            try:
                res = fn(*args, **kwargs)
            except BaseException as exc:
                future.set_exception(exc)
                del exc
            else:
                future.set_result(res)

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
        with self._state_lock:
            if self._closed:
                raise RuntimeError("cannot schedule new futures after shutdown")
            future: Future[Any] = Future()
            self._pending.append((future, fn, args, kwargs))
            if self._idle_workers == 0 and len(self._daemon_threads) < self._max_workers:
                idx = len(self._daemon_threads)
                prefix = self._thread_name_prefix or "pypepper-wf"
                t = Thread(
                    name=f"{prefix}_{idx}",
                    target=self._worker_loop,
                    daemon=True,
                )
                self._daemon_threads.add(t)
                t.start()
            self._work_cv.notify()
            return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self._state_lock:
            self._closed = True
            if cancel_futures:
                while self._pending:
                    future, _fn, _args, _kwargs = self._pending.popleft()
                    future.cancel()
            self._work_cv.notify_all()
            threads = list(self._daemon_threads) if wait else []
        for t in threads:
            t.join()


def shutdown_soft_timeout_pool(wait: bool = False, *, cancel_futures: bool = True) -> None:
    """Shut down the shared soft-timeout worker pool and clear the module reference."""
    global _soft_timeout_pool_ref
    with _pool_lock:
        pool = _soft_timeout_pool_ref
        _soft_timeout_pool_ref = None
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=cancel_futures)


atexit.register(shutdown_soft_timeout_pool)


def _soft_timeout_pool() -> ThreadPoolExecutor:
    """Lazily create the shared soft-timeout executor (tests may replace the ref)."""
    global _soft_timeout_pool_ref
    if _soft_timeout_pool_ref is not None:
        return _soft_timeout_pool_ref
    with _pool_lock:
        if _soft_timeout_pool_ref is None:
            _soft_timeout_pool_ref = _DaemonThreadPoolExecutor(
                max_workers=_SOFT_TIMEOUT_MAX_WORKERS,
                thread_name_prefix="pypepper-wf",
            )
        return _soft_timeout_pool_ref


def clear_inflight_for_tests() -> None:
    """Clear tracked in-flight soft-timeout futures (tests)."""
    with _inflight_lock:
        _inflight.clear()


def _task_cancel_event(task: Task) -> Event | None:
    ctx = getattr(task, "context", None)
    if ctx is None:
        return None
    raw = ctx.context.get(CANCEL_EVENT_KEY)
    return raw if isinstance(raw, Event) else None


class IWorkflow(IBase, metaclass=ABCMeta):
    tasks: list[Task]


class Workflow(IWorkflow):
    def __init__(self) -> None:
        self.tasks: list[Task] = []

    def add_task(self, task: Task) -> None:
        self.tasks.append(task)

    def add_tasks(self, tasks: list[Task]) -> None:
        self.tasks.extend(tasks)

    def get_tasks(self) -> list[Task]:
        return self.tasks

    def run(self) -> list[object]:
        """
        Sequentially execute tasks.

        Per task:
        - ``round_times`` outer rounds (default 1); each round has its own retry budget.
          Success returns early; later rounds run only after a full failed inner budget.
        - ``round_timeout`` seconds per execute attempt (0 = none). Timeout counts as a
          failed attempt. Queued work is cancelled when possible (``timed out before
          start``). Started work is **joined** before the next retry or ``run()``
          return (``execute still running``). ``round_timeout_join`` bounds that
          wait (``0`` = forever); a still-running Future blocks a later attempt
          for the same task. A hung execute with infinite join blocks this workflow /
          Worker. Concurrent timeout executes are capped (``_SOFT_TIMEOUT_MAX_WORKERS``);
          further work queues and a short timeout may fire before the task starts.
        - Retry modes: until false → ``retry_count + 1``; until + count 0 → per-round
          ``retry_until_max``; until + count > 0 → ``retry_count + 1`` (max ignored).
        - ``optional``: failed optional tasks continue the workflow.

        Non-optional task failure after all rounds/attempts aborts the workflow.
        """
        from pypepper.common.tracing import get_tracer

        with get_tracer("pypepper.scheduler").start_as_current_span("scheduler.workflow.run"):
            if len(self.tasks) == 0:
                return []

            results: list[object] = []
            for task in self.tasks:
                result = self._run_task(task)
                results.append(result)
            return results

    @staticmethod
    def _attempts_per_round(task: Task) -> int:
        retry_count = int(task.retry_count or 0)
        if task.retry_until_completed and retry_count == 0:
            return max(1, int(task.retry_until_max))
        return max(1, retry_count + 1)

    @staticmethod
    def _execute_once(task: Task) -> object | None:
        executor = task.executor
        if executor is None:
            return None

        timeout = int(task.round_timeout or 0)
        if timeout <= 0:
            return cast(object | None, executor.execute(task, task.context))

        placeholder: Future[object | None] = Future()
        with _inflight_lock:
            existing = _inflight.get(task.id)
            if existing is not None and not existing.done():
                raise TimeoutError(
                    f"Task execute still running from a previous attempt: id={task.id}, name={task.name}"
                )
            _inflight[task.id] = placeholder

        def _clear_inflight(fut: Future[object | None], task_id: str = task.id) -> None:
            with _inflight_lock:
                current = _inflight.get(task_id)
                if current is fut or current is placeholder:
                    _inflight.pop(task_id, None)

        try:
            future: Future[object | None] = _soft_timeout_pool().submit(executor.execute, task, task.context)
        except BaseException:
            _clear_inflight(placeholder)
            raise

        with _inflight_lock:
            if _inflight.get(task.id) is placeholder:
                _inflight[task.id] = future
        future.add_done_callback(_clear_inflight)
        try:
            return cast(object | None, future.result(timeout=timeout))
        except FuturesTimeoutError as e:
            if future.done():
                return cast(object | None, future.result())
            if future.cancel():
                _clear_inflight(future)
                raise TimeoutError(
                    f"Task execute timed out before start "
                    f"(round_timeout={timeout}s, still queued): id={task.id}, name={task.name}"
                ) from e
            if future.done():
                return cast(object | None, future.result())
            join_timeout = int(task.round_timeout_join or 0)
            try:
                if join_timeout > 0:
                    future.result(timeout=join_timeout)
                else:
                    future.result()
            except FuturesTimeoutError as join_exc:
                log.warn(
                    f"Task execute exceeded round_timeout={timeout}s "
                    f"(execute still running after join_timeout={join_timeout}s): "
                    f"id={task.id}, name={task.name}"
                )
                raise TimeoutError(
                    f"Task execute exceeded round_timeout={timeout}s "
                    f"(execute still running): id={task.id}, name={task.name}"
                ) from join_exc
            except Exception as execute_exc:
                log.warn(
                    f"Task execute exceeded round_timeout={timeout}s "
                    f"(execute still running): id={task.id}, name={task.name}, error={execute_exc}"
                )
                raise TimeoutError(
                    f"Task execute exceeded round_timeout={timeout}s "
                    f"(execute still running): id={task.id}, name={task.name}"
                ) from e
            raise TimeoutError(
                f"Task execute exceeded round_timeout={timeout}s "
                f"(execute still running): id={task.id}, name={task.name}"
            ) from e
        finally:
            if future.done():
                _clear_inflight(future)

    def _run_task(self, task: Task) -> object | None:
        rounds = max(1, int(task.round_times or 1))
        attempts = self._attempts_per_round(task)
        last_error: Exception | None = None
        cancel_event = _task_cancel_event(task)

        for round_idx in range(rounds):
            for attempt in range(attempts):
                if cancel_event is not None and cancel_event.is_set():
                    log.info(f"Task cancelled before attempt: id={task.id}, name={task.name}")
                    return None
                try:
                    return self._execute_once(task)
                except Exception as e:
                    last_error = e
                    log.warn(
                        f"Task failed: id={task.id}, name={task.name}, "
                        f"round={round_idx + 1}/{rounds}, attempt={attempt + 1}/{attempts}, error={e}"
                    )
                    if attempt + 1 < attempts and task.retry_delay:
                        if cancel_event is not None:
                            if cancel_event.wait(task.retry_delay):
                                log.info(f"Task retry delay interrupted by cancel: id={task.id}, name={task.name}")
                                return None
                        else:
                            time.sleep(task.retry_delay)

        if task.optional:
            log.warn(f"Optional task failed, continuing: id={task.id}, error={last_error}")
            return None

        raise last_error if last_error else RuntimeError(f"Task failed: {task.id}")
