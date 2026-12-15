import asyncio
import threading

import pytest

from pypepper.scheduler import channel
from pypepper.scheduler.channel import Channel, manager

SEND_ROUND = 3
TOTAL_LENGTH = 2 * SEND_ROUND


@pytest.mark.asyncio
async def send(chan: Channel, num: int):
    ret = False
    for i in range(SEND_ROUND):
        ret = await chan.send(f"{num}:{i}")
    return ret


@pytest.mark.asyncio
async def receive(chan):
    received: list[object] = []
    while not chan.stop:
        value = await chan.receive()
        received.append(value)
        if len(received) == TOTAL_LENGTH:
            return received
    return received


async def fill(chan: Channel):
    for num in range(2):
        ret = await send(chan, num)
        assert ret in ("ok", "full")
    return chan.length()


@pytest.mark.asyncio
async def test_channel():
    for _i in range(2):
        chan = channel.new()
        enqueued = await fill(chan)
        assert enqueued == TOTAL_LENGTH
        items = await receive(chan)
        assert len(items) == TOTAL_LENGTH
        assert chan.length() == 0


@pytest.mark.asyncio
async def test_channel_full():
    chan = channel.new(1)
    assert await chan.send("first") == "ok"
    assert await chan.send("second") == "full"
    assert chan.length() == 1
    assert await chan.receive() == "first"
    assert chan.length() == 0


def test_channel_manager():
    manager = channel.manager

    ret = manager.get("NotExistJob")
    assert ret is None

    ret = manager.remove("NotExistJob")
    assert ret is None

    chan1 = channel.manager.available("job1")
    chan2 = channel.manager.available("job2")

    manager.put("job1", chan1)
    manager.put("job2", chan2)

    ret_chan1 = manager.get("job1")
    assert ret_chan1 is chan1

    ret_chan2 = manager.get("job2")
    assert ret_chan2 is chan2

    manager.remove("job1")
    ret_chan1_after = manager.get("job1")
    assert ret_chan1_after is None

    manager.remove("job2")
    ret_chan2_after = manager.get("job2")
    assert ret_chan2_after is None

    print("All channel removed")


def test_channel_manager_rejects_empty_key_and_channel():
    manager = channel.manager
    with pytest.raises(ValueError, match="invalid key"):
        manager.get("")
    with pytest.raises(ValueError, match="invalid key"):
        manager.put("", channel.new())
    with pytest.raises(ValueError, match="invalid channel"):
        manager.put("job-empty-chan", None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid key"):
        manager.remove("")
    with pytest.raises(ValueError, match="invalid key"):
        manager.new("")
    with pytest.raises(ValueError, match="invalid key"):
        manager.available("")
    assert "" not in manager._job_channel


def test_channel_manager_put_none_does_not_mutate():
    manager = channel.manager
    chan = channel.new()
    manager.put("keep", chan)
    with pytest.raises(ValueError, match="invalid channel"):
        manager.put("keep", None)  # type: ignore[arg-type]
    assert manager.get("keep") is chan


def test_channel_validation_survives_python_optimize():
    from tests.support.optimize import assert_valueerror_under_optimize

    assert_valueerror_under_optimize("from pypepper.scheduler.channel import manager; manager.get('')", "invalid key")
    assert_valueerror_under_optimize(
        "from pypepper.scheduler.channel import manager; manager.new('')",
        "invalid key",
    )
    assert_valueerror_under_optimize(
        "from pypepper.scheduler import channel; channel.manager.put('k', None)",
        "invalid channel",
    )


@pytest.mark.asyncio
async def test_channel_manager_maxsize_applies_only_on_first_create():
    manager = channel.manager
    key = "bounded-once"
    manager.remove(key)

    bounded = manager.new(key, maxsize=1)
    again = manager.available(key, maxsize=0)
    assert again is bounded

    assert await bounded.send("a") == "ok"
    assert await bounded.send("b") == "full"

    manager.remove(key)


@pytest.mark.asyncio
async def test_channel_manager_ignores_maxsize_after_unbounded_create():
    manager = channel.manager
    key = "unbounded-first"
    manager.remove(key)

    unbounded = manager.available(key)  # default maxsize=0
    again = manager.new(key, maxsize=1)
    assert again is unbounded

    assert await unbounded.send("a") == "ok"
    assert await unbounded.send("b") == "ok"

    manager.remove(key)


def test_channel_manager_new_maxsize_scheduled_raises_channel_full():
    import asyncio

    from pypepper.scheduler.job import ChannelFullError, ChannelStoppedError, Job

    manager = channel.manager
    channel_id = "mgr-new-bounded-full"
    manager.remove(channel_id)
    bounded = manager.new(channel_id, maxsize=1)
    assert asyncio.run(bounded.send("occupier")) == "ok"
    try:
        job = Job(category="x", channel_id=channel_id)
        with pytest.raises(ChannelFullError, match="channel full") as ei:
            job.scheduled()
        assert not isinstance(ei.value, ChannelStoppedError)
        assert "channel stopped" not in str(ei.value)
    finally:
        manager.remove(channel_id)


@pytest.mark.asyncio
async def test_send_full_then_stop_stays_full():
    chan = Channel(maxsize=1)
    assert await chan.send("occupier") == "ok"
    result = await chan.send("late")
    chan.request_stop()
    assert result == "full"
    assert await chan.send("after-stop") == "stopped"


@pytest.mark.asyncio
async def test_async_run_full_is_full_even_if_later_stopped():
    from pypepper.scheduler.job import ChannelFullError, Job, Processor

    chan = Channel(maxsize=1)
    assert await chan.send("occupier") == "ok"
    job = Job(category="x", channel_id="full-then-stop")
    with pytest.raises(ChannelFullError, match="channel full"):
        await Processor.async_run(job, chan)
    chan.request_stop()


@pytest.mark.asyncio
async def test_channel_receive_cancel_does_not_swallow_next_item():
    chan = Channel()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(chan.receive(), timeout=0.05)

    assert await chan.send("job-after-cancel") == "ok"
    assert chan.length() == 1
    assert await asyncio.wait_for(chan.receive(), timeout=0.5) == "job-after-cancel"


@pytest.mark.asyncio
async def test_channel_receive_cancel_requeues_popped_item():
    chan = Channel()
    recv_task = asyncio.create_task(chan.receive())
    await asyncio.sleep(0)

    assert await chan.send("popped-before-cancel") == "ok"
    recv_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await recv_task

    assert await asyncio.wait_for(chan.receive(), timeout=0.5) == "popped-before-cancel"


def test_channel_cross_thread_send_nowait_send_and_request_stop():
    import time

    chan = Channel()
    received: list[object] = []
    ready = threading.Event()
    warmed = threading.Event()
    drained_all = threading.Event()
    errors: list[BaseException] = []

    async def consumer() -> None:
        ready.set()
        while True:
            item = await chan.receive()
            if item is None:
                return
            received.append(item)
            if item == "warm":
                warmed.set()
            if len(received) == 3:
                drained_all.set()

    def run_consumer() -> None:
        try:
            asyncio.run(consumer())
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=run_consumer, daemon=True)
    t.start()
    assert ready.wait(timeout=2.0)

    # Ensure consumer enters receive() and binds _loop before exercising foreign-loop sends.
    assert chan.send_nowait("warm") == "ok"
    assert warmed.wait(timeout=2.0)
    deadline = time.monotonic() + 2.0
    while chan._loop is None and time.monotonic() < deadline:
        time.sleep(0.005)
    assert chan._loop is not None
    time.sleep(0.01)

    assert chan.send_nowait("sync-item") == "ok"

    async def foreign_send() -> str:
        return await chan.send("foreign-loop-item")

    assert asyncio.run(foreign_send()) == "ok"
    assert drained_all.wait(timeout=2.0)

    chan.request_stop()
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert errors == []
    assert received == ["warm", "sync-item", "foreign-loop-item"]
    assert chan.send_nowait("after-stop") == "stopped"
    assert asyncio.run(chan.send("after-stop-async")) == "stopped"


def test_channel_manager_remove_missing_key_returns_none():
    key_a = "remove-missing-test-existing"
    key_missing = "remove-missing-test-absent"
    chan = Channel()
    manager.put(key_a, chan)
    try:
        assert manager.remove(key_missing) is None
        assert manager.get(key_a) is chan
    finally:
        assert manager.remove(key_a) is chan
        assert manager.remove(key_a) is None


@pytest.mark.asyncio
async def test_channel_receive_outer_cancel_during_pending_cleanup_does_not_swallow(monkeypatch):
    chan = Channel()
    cleanup_entered = asyncio.Event()
    cleanup_release = asyncio.Event()
    orig_wait = chan._stopped.wait

    async def blocking_cleanup_wait() -> bool:
        try:
            return await orig_wait()
        except asyncio.CancelledError:
            cleanup_entered.set()
            await cleanup_release.wait()
            raise

    monkeypatch.setattr(chan._stopped, "wait", blocking_cleanup_wait)
    recv_task = asyncio.create_task(chan.receive())
    await asyncio.sleep(0)

    # get_task wins while stop_task is cancelled and pauses during cleanup await.
    assert await chan.send("popped-before-pending-cancel") == "ok"
    await asyncio.wait_for(cleanup_entered.wait(), timeout=1.0)

    recv_task.cancel()
    cleanup_release.set()
    with pytest.raises(asyncio.CancelledError):
        await recv_task

    # Already-popped item was requeued rather than lost when outer cancel hit pending cleanup.
    assert await asyncio.wait_for(chan.receive(), timeout=0.5) == "popped-before-pending-cancel"


@pytest.mark.asyncio
async def test_channel_bounded_requeue_preserves_item_without_exceeding_maxsize():
    chan = Channel(maxsize=1)
    recv_task = asyncio.create_task(chan.receive())
    await asyncio.sleep(0)

    assert await chan.send("first") == "ok"
    await asyncio.sleep(0)  # allow get_task to pop "first" from _queue
    assert await chan.send("second") == "ok"  # producer fills freed slot before cancel

    recv_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await recv_task

    assert chan._queue.qsize() <= 1
    assert chan.length() == 2
    assert await chan.send("third") == "full"
    assert await asyncio.wait_for(chan.receive(), timeout=0.5) == "first"
    assert await asyncio.wait_for(chan.receive(), timeout=0.5) == "second"


def test_channel_request_stop_on_paused_loop_wakes_on_resume():
    chan = Channel()
    loop = asyncio.new_event_loop()
    try:
        recv_task = loop.create_task(chan.receive())
        loop.run_until_complete(asyncio.sleep(0))
        assert chan._loop is loop
        assert not loop.is_running()

        # Request stop from a foreign thread while target loop is merely paused, not closed.
        t = threading.Thread(target=chan.request_stop)
        t.start()
        t.join(timeout=2.0)

        assert loop.run_until_complete(asyncio.wait_for(recv_task, timeout=1.0)) is None
    finally:
        loop.close()


if __name__ == "__main__":
    pytest.main()
