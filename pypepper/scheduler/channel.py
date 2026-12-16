"""Async job channels and channel manager."""

from __future__ import annotations

import asyncio
import contextlib
from asyncio import Queue, QueueEmpty, QueueFull
from collections import deque
from collections.abc import Callable, MutableMapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FuturesTimeoutError
from threading import Lock
from typing import Any, Literal

from pypepper.common.log import log

SendResult = Literal["ok", "full", "stopped"]
SEND_OK: SendResult = "ok"
SEND_FULL: SendResult = "full"
SEND_STOPPED: SendResult = "stopped"


def _running_loop_or_none() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


class Channel:
    def __init__(self, maxsize: int = 0) -> None:
        self._stop = False
        self._queue: Queue[Any] = Queue(maxsize)
        # Wakes a blocked ``receive()`` without consuming queue capacity.
        self._stopped = asyncio.Event()
        # Serializes send vs request_stop and loop binding across threads.
        self._op_lock = Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._receivers = 0
        # Stores unconsumed popped items when a concurrent producer filled a bounded queue.
        self._putback: deque[Any] = deque()
        # Tail buffer used for paused foreign loops without busy-polling or jumping ahead.
        self._deferred_puts: deque[Any] = deque()

    @property
    def stop(self) -> bool:
        """True after :meth:`request_stop` (read-only; use ``request_stop()`` to stop)."""
        return self._stop

    def _total_queued_no_lock(self) -> int:
        return self._queue.qsize() + len(self._putback) + len(self._deferred_puts)

    def _pop_ready_no_lock(self) -> tuple[Any, bool]:
        if self._putback:
            return self._putback.popleft(), True
        try:
            return self._queue.get_nowait(), True
        except QueueEmpty:
            pass
        if self._deferred_puts:
            return self._deferred_puts.popleft(), True
        return None, False

    def _flush_deferred(self) -> None:
        running = _running_loop_or_none()
        with self._op_lock:
            queue_loop = getattr(self._queue, "_loop", None)
            if queue_loop is not None and running is not None and queue_loop is not running:
                return
            while self._deferred_puts and (self._queue.maxsize <= 0 or not self._queue.full()):
                self._queue.put_nowait(self._deferred_puts[0])
                self._deferred_puts.popleft()

    def _check_enqueue_no_lock(self) -> SendResult | None:
        if self._stop:
            return SEND_STOPPED
        if self._queue.maxsize > 0 and self._total_queued_no_lock() >= self._queue.maxsize:
            return SEND_FULL
        return None

    def _put_no_lock(self, value: Any) -> SendResult:
        rejected = self._check_enqueue_no_lock()
        if rejected is not None:
            return rejected
        if self._deferred_puts:
            self._deferred_puts.append(value)
            return SEND_OK
        try:
            self._queue.put_nowait(value)
            return SEND_OK
        except QueueFull:
            return SEND_FULL

    def _put_deferred_no_lock(
        self,
        target_loop: asyncio.AbstractEventLoop,
        value: Any,
        *,
        on_committed: Callable[[], None] | None = None,
    ) -> SendResult:
        rejected = self._check_enqueue_no_lock()
        if rejected is not None:
            return rejected
        self._deferred_puts.append(value)
        if on_committed is not None:
            on_committed()
        if not target_loop.is_closed():
            with contextlib.suppress(RuntimeError):
                target_loop.call_soon_threadsafe(self._flush_deferred)
        return SEND_OK

    def _finish_unrunning_foreign_put(
        self,
        target_loop: asyncio.AbstractEventLoop,
        value: Any,
        cfut: Future[SendResult],
        on_committed: Callable[[], None] | None = None,
    ) -> SendResult:
        if target_loop.is_closed():
            res = self._put_locked(value, on_committed=on_committed)
        else:
            res = self._put_deferred_locked(target_loop, value, on_committed=on_committed)
        if not cfut.done():
            cfut.set_result(res)
        return res

    def _release_receiver_no_lock(self, loop: asyncio.AbstractEventLoop) -> None:
        self._receivers -= 1
        if self._receivers == 0 and self._loop is loop:
            self._loop = None

    def _put_deferred_locked(
        self,
        target_loop: asyncio.AbstractEventLoop,
        value: Any,
        *,
        on_committed: Callable[[], None] | None = None,
    ) -> SendResult:
        with self._op_lock:
            return self._put_deferred_no_lock(target_loop, value, on_committed=on_committed)

    def _put_locked(self, value: Any, *, on_committed: Callable[[], None] | None = None) -> SendResult:
        with self._op_lock:
            res = self._put_no_lock(value)
            if res == SEND_OK and on_committed is not None:
                on_committed()
            return res

    def _foreign_loop_locked(self, caller_loop: asyncio.AbstractEventLoop | None) -> asyncio.AbstractEventLoop | None:
        target_loop = self._loop
        if target_loop is not None and target_loop is not caller_loop and not target_loop.is_closed():
            return target_loop
        return None

    def _rebind_for_loop_locked(self, loop: asyncio.AbstractEventLoop) -> None:
        """Migrate loop-bound AsyncIO primitives when reusing a Channel sequentially."""
        queue_loop = getattr(self._queue, "_loop", None)
        stopped_loop = getattr(self._stopped, "_loop", None)
        if (queue_loop is not None and queue_loop is not loop) or (
            stopped_loop is not None and stopped_loop is not loop
        ):
            old_queue = self._queue
            new_queue: Queue[Any] = Queue(old_queue.maxsize)
            while True:
                try:
                    new_queue.put_nowait(old_queue.get_nowait())
                except QueueEmpty:
                    break
            self._queue = new_queue
            new_stopped = asyncio.Event()
            if self._stop:
                new_stopped.set()
            self._stopped = new_stopped

    def _enqueue_or_foreign_loop(
        self,
        value: Any,
        *,
        on_committed: Callable[[], None] | None = None,
    ) -> SendResult | asyncio.AbstractEventLoop:
        """
        Enqueue directly under ``_op_lock`` when safe, or return the foreign consumer loop.
        """
        caller_loop = _running_loop_or_none()
        with self._op_lock:
            if self._stop:
                return SEND_STOPPED
            target_loop = self._foreign_loop_locked(caller_loop)
            if target_loop is not None:
                if not target_loop.is_running():
                    return self._put_deferred_no_lock(target_loop, value, on_committed=on_committed)
                return target_loop
            res = self._put_no_lock(value)
            if res == SEND_OK and on_committed is not None:
                on_committed()
            return res

    def _schedule_foreign_put(
        self,
        target_loop: asyncio.AbstractEventLoop,
        value: Any,
        *,
        on_committed: Callable[[], None] | None = None,
    ) -> tuple[Future[SendResult], Callable[[], bool]]:
        cfut: Future[SendResult] = Future()
        claim_lock = Lock()
        claimed = False

        def _try_claim() -> bool:
            nonlocal claimed
            with claim_lock:
                if claimed:
                    return False
                claimed = True
                return True

        def _deliver() -> None:
            if not _try_claim():
                return
            try:
                res = self._put_locked(value, on_committed=on_committed)
            except BaseException as exc:
                if not cfut.done():
                    cfut.set_exception(exc)
            else:
                if not cfut.done():
                    cfut.set_result(res)

        try:
            target_loop.call_soon_threadsafe(_deliver)
        except RuntimeError:
            # Target loop closed between inspection and scheduling; fall back locally.
            if _try_claim():
                cfut.set_result(self._put_locked(value, on_committed=on_committed))
        return cfut, _try_claim

    def _requeue_unconsumed(self, value: Any) -> None:
        # Preserve FIFO order without exceeding bounded _queue maxsize or dropping admitted jobs.
        with self._op_lock:
            internal_queue = getattr(self._queue, "_queue", None)
            if isinstance(internal_queue, deque) and (
                self._queue.maxsize <= 0 or len(internal_queue) < self._queue.maxsize
            ):
                internal_queue.appendleft(value)
                wakeup = getattr(self._queue, "_wakeup_next", None)
                getters = getattr(self._queue, "_getters", None)
                if callable(wakeup) and getters is not None:
                    wakeup(getters)
                return
            if self._queue.maxsize <= 0 or not self._queue.full():
                try:
                    self._queue.put_nowait(value)
                    return
                except QueueFull:
                    pass
            self._putback.appendleft(value)

    async def _send_with_commit(
        self,
        value: Any,
        *,
        on_committed: Callable[[], None] | None = None,
    ) -> SendResult:
        outcome = self._enqueue_or_foreign_loop(value, on_committed=on_committed)
        if isinstance(outcome, str):
            return outcome

        target_loop = outcome
        cfut, try_claim = self._schedule_foreign_put(target_loop, value, on_committed=on_committed)
        fut = asyncio.wrap_future(cfut)
        try:
            while not fut.done():
                await asyncio.wait({fut}, timeout=0.05)
                if fut.done():
                    break
                if target_loop.is_closed() or not target_loop.is_running():
                    if try_claim():
                        return self._finish_unrunning_foreign_put(target_loop, value, cfut, on_committed=on_committed)
                    return await fut
            return await fut
        except BaseException:
            if try_claim():
                fut.cancel()
            raise

    async def send(self, value: Any) -> SendResult:
        """
        Enqueue ``value`` safely from any event loop or thread.

        Returns ``ok``, ``full``, or ``stopped``. The reason is decided under the
        same lock as :meth:`request_stop` (a successful enqueue and a stop-reject
        are mutually exclusive). Cross-loop sends marshal via ``call_soon_threadsafe``.
        Prefer ``Job.scheduled()`` or ``Job.async_scheduled()`` for typed errors.
        """
        return await self._send_with_commit(value)

    def send_nowait(self, value: Any) -> SendResult:
        """
        Synchronously enqueue ``value`` safely from any thread or loop.

        Returns ``ok``, ``full``, or ``stopped``. Cross-thread/cross-loop calls
        marshal through the active consumer loop via ``call_soon_threadsafe``.
        """
        outcome = self._enqueue_or_foreign_loop(value)
        if isinstance(outcome, str):
            return outcome

        target_loop = outcome
        cfut, try_claim = self._schedule_foreign_put(target_loop, value)
        while True:
            try:
                return cfut.result(timeout=0.05)
            except FuturesTimeoutError:
                if target_loop.is_closed() or not target_loop.is_running():
                    if try_claim():
                        return self._finish_unrunning_foreign_put(target_loop, value, cfut)
                    return cfut.result()

    async def receive(self) -> Any | None:
        """
        Wait for the next item, or ``None`` when stop wins and the queue is empty.

        Cases:
        1. ``stop`` already set: non-blocking dequeue via ``get_nowait``, or ``None``
           if empty (deterministic drain).
        2. Live wait: race queue ``get`` against the stop event. A completed ``get``
           is preferred. If stop wins, drain one ready item via ``get_nowait`` so
           leftovers are not abandoned.
        3. Cancellation of ``receive()`` itself cancels both helper tasks and
           returns any already-popped item back to the queue before re-raising.
        4. ``Worker.run_once`` always calls ``receive`` (including after stop) so
           queued jobs are processed before the consumer exits.

        Do not enqueue ``None`` as a job payload: ``None`` means stop / empty.
        """
        loop = asyncio.get_running_loop()
        with self._op_lock:
            if self._loop is not None and self._loop is not loop:
                if self._receivers > 0 and not self._loop.is_closed():
                    raise RuntimeError("Channel cannot receive concurrently on multiple active event loops")
                self._receivers = 0
                self._loop = None
            self._rebind_for_loop_locked(loop)
            self._receivers += 1
            self._loop = loop
            stopped_now = self._stop
            if self._putback or (stopped_now and (not self._queue.empty() or self._deferred_puts)):
                ready_item, has_ready = self._pop_ready_no_lock()
                if has_ready:
                    self._release_receiver_no_lock(loop)
                    return ready_item
            if not stopped_now and self._queue.empty() and self._deferred_puts:
                item = self._deferred_puts.popleft()
                self._release_receiver_no_lock(loop)
                return item

        try:
            if stopped_now:
                with self._op_lock:
                    ready_item, has_ready = self._pop_ready_no_lock()
                    return ready_item if has_ready else None

            get_task = asyncio.create_task(self._queue.get())
            stop_task = asyncio.create_task(self._stopped.wait())
            try:
                _done, pending = await asyncio.wait(
                    {get_task, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                for task in pending:
                    try:
                        await task
                    except asyncio.CancelledError:
                        cur_task = asyncio.current_task()
                        if not task.cancelled() or (cur_task is not None and cur_task.cancelling()):
                            raise
            except BaseException:
                for task in (get_task, stop_task):
                    if not task.done():
                        task.cancel()
                for task in (get_task, stop_task):
                    if not task.done():
                        with contextlib.suppress(asyncio.CancelledError):
                            await task
                    elif not task.cancelled():
                        task.exception()
                if get_task.done() and not get_task.cancelled() and get_task.exception() is None:
                    self._requeue_unconsumed(get_task.result())
                raise

            # Prefer a completed get even if it finished while we cancelled siblings.
            if get_task.done() and not get_task.cancelled():
                return get_task.result()
            if stop_task.done() and not stop_task.cancelled():
                stop_exc = stop_task.exception()
                if stop_exc is not None:
                    raise stop_exc
            with self._op_lock:
                ready_item, has_ready = self._pop_ready_no_lock()
                return ready_item if has_ready else None
        finally:
            with self._op_lock:
                self._release_receiver_no_lock(loop)

    def request_stop(self) -> None:
        """Mark the channel stopped and wake a blocked ``receive()`` if needed."""
        caller_loop = _running_loop_or_none()
        with self._op_lock:
            if self._stop:
                return
            self._stop = True
            target_loop = self._foreign_loop_locked(caller_loop)
            if target_loop is None:
                self._stopped.set()
                return
        try:
            target_loop.call_soon_threadsafe(self._stopped.set)
        except RuntimeError:
            self._stopped.set()

    def length(self) -> int:
        with self._op_lock:
            return self._total_queued_no_lock()


def new(maxsize: int = 0) -> Channel:
    return Channel(maxsize=maxsize)


class ChannelManager:
    _instance: ChannelManager | None = None
    _init_lock = Lock()
    _lock: Lock
    _job_channel: MutableMapping[str, Channel]

    def __new__(cls) -> ChannelManager:
        with cls._init_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._lock = Lock()
                inst._job_channel = {}
                cls._instance = inst
            return cls._instance

    def __init__(self) -> None:
        pass

    def put(self, key: str, chan: Channel) -> None:
        if not key:
            raise ValueError("invalid key")
        if chan is None:
            raise ValueError("invalid channel")

        with self._lock:
            self._job_channel[key] = chan

    def get(self, key: str) -> Channel | None:
        if not key:
            raise ValueError("invalid key")

        with self._lock:
            if len(self._job_channel) == 0:
                return None

            return self._job_channel.get(key)

    def remove(self, key: str) -> Channel | None:
        if not key:
            raise ValueError("invalid key")

        with self._lock:
            return self._job_channel.pop(key, None)

    def new(self, key: str, maxsize: int = 0) -> Channel:
        """
        Return the channel for ``key``, creating it on first use.

        ``maxsize`` applies only when the channel is created (``0`` = unbounded).
        If the key already exists, the existing channel is returned and ``maxsize``
        is ignored (create bounded channels before Worker/dispatch).
        """
        if not key:
            raise ValueError("invalid key")
        with self._lock:
            chan = self._job_channel.get(key)
            if chan is None:
                chan = Channel(maxsize=maxsize)
                self._job_channel[key] = chan
            elif maxsize != 0 and chan._queue.maxsize != maxsize:
                log.debug(
                    f"Channel {key!r} already exists (maxsize={chan._queue.maxsize}); "
                    f"ignoring requested maxsize={maxsize}"
                )
            return chan

    def available(self, key: str, maxsize: int = 0) -> Channel:
        """Alias for :meth:`new` (``maxsize`` applies only on first create)."""
        return self.new(key, maxsize=maxsize)


manager = ChannelManager()
