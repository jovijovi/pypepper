import asyncio

import pytest

from pypepper.exceptions import InternalException
from pypepper.network.http.sse.connection import SSEConnection, SSEConnectionLimitError, SSEConnectionManager
from pypepper.network.http.sse.event import SSEEvent


@pytest.mark.asyncio
async def test_connection_creation():
    """Test connection creation"""
    manager = SSEConnectionManager()

    connection = await manager.connect(
        connection_id="test-conn-1",
        last_event_id="evt-100",
        client_ip="127.0.0.1",
        api_key="test-key",
    )

    assert connection is not None
    assert connection.connection_id == "test-conn-1"
    assert connection.last_event_id == "evt-100"
    assert not connection.is_closed()
    assert connection.context.context.get("client_ip") == "127.0.0.1"
    assert connection.context.context.get("api_key") == "test-key"

    # Cleanup
    await manager.disconnect("test-conn-1")


@pytest.mark.asyncio
async def test_connection_auto_id():
    """Test auto-generated connection ID"""
    manager = SSEConnectionManager()

    connection = await manager.connect()

    assert connection is not None
    assert connection.connection_id is not None
    assert len(connection.connection_id) > 0

    # Cleanup
    await manager.disconnect(connection.connection_id)


@pytest.mark.asyncio
async def test_connection_send_event():
    """Test sending event"""
    manager = SSEConnectionManager()
    connection = await manager.connect(connection_id="test-conn-2")

    # Send event
    event = SSEEvent(data={"test": "value"}, event="test", id="evt-1")
    success = await connection.send(event)

    assert success is True

    # Read from queue
    received_event = await asyncio.wait_for(connection._queue.get(), timeout=1.0)
    assert received_event.data == {"test": "value"}
    assert received_event.event == "test"

    # Cleanup
    await manager.disconnect("test-conn-2")


@pytest.mark.asyncio
async def test_connection_ping():
    """Test heartbeat"""
    manager = SSEConnectionManager()
    connection = await manager.connect(connection_id="test-conn-3")

    await connection.ping()

    # Read heartbeat from queue
    ping_event = await asyncio.wait_for(connection._queue.get(), timeout=1.0)
    assert ping_event.comment == "heartbeat"

    # Cleanup
    await manager.disconnect("test-conn-3")


@pytest.mark.asyncio
async def test_connection_disconnect():
    """Test disconnection"""
    manager = SSEConnectionManager()
    connection = await manager.connect(connection_id="test-conn-4")

    assert not connection.is_closed()

    await manager.disconnect("test-conn-4")

    assert connection.is_closed()
    assert manager.get_connection("test-conn-4") is None


@pytest.mark.asyncio
async def test_connection_manager_broadcast():
    """Test broadcast to all connections"""
    manager = SSEConnectionManager()

    # Create multiple connections
    conn1 = await manager.connect(connection_id="test-conn-5")
    conn2 = await manager.connect(connection_id="test-conn-6")
    conn3 = await manager.connect(connection_id="test-conn-7")

    # Broadcast event
    broadcast_event = SSEEvent(
        data={"broadcast": "message"},
        event="broadcast",
        id="bcast-1",
    )
    count = await manager.broadcast(broadcast_event)

    assert count == 3

    # Verify all connections received the event
    evt1 = await asyncio.wait_for(conn1._queue.get(), timeout=1.0)
    evt2 = await asyncio.wait_for(conn2._queue.get(), timeout=1.0)
    evt3 = await asyncio.wait_for(conn3._queue.get(), timeout=1.0)

    assert evt1.data == {"broadcast": "message"}
    assert evt2.data == {"broadcast": "message"}
    assert evt3.data == {"broadcast": "message"}

    # Cleanup
    await manager.disconnect("test-conn-5")
    await manager.disconnect("test-conn-6")
    await manager.disconnect("test-conn-7")


@pytest.mark.asyncio
async def test_connection_manager_get_all():
    """Test getting all connections"""
    manager = SSEConnectionManager()

    initial_count = len(manager.get_all_connections())

    conn1 = await manager.connect(connection_id="test-conn-8")
    conn2 = await manager.connect(connection_id="test-conn-9")
    assert conn1.connection_id == "test-conn-8"
    assert conn2.connection_id == "test-conn-9"

    all_connections = manager.get_all_connections()
    assert len(all_connections) == initial_count + 2

    # Cleanup
    await manager.disconnect("test-conn-8")
    await manager.disconnect("test-conn-9")


@pytest.mark.asyncio
async def test_connection_queue_full():
    """Test queue full handling"""
    manager = SSEConnectionManager()
    try:
        # Use a smaller queue in tests to keep runtime short.
        queue = asyncio.Queue(maxsize=20)
        connection = SSEConnection(
            connection_id="test-conn-10",
            queue=queue,
        )
        with manager._lock:
            manager._connections["test-conn-10"] = connection

        # Fill queue to capacity
        for i in range(20):
            event = SSEEvent(data={"index": i}, event="fill", id=f"evt-{i}")
            success = await connection.send(event)
            assert success is True

        # Try to send one more (should be dropped)
        overflow_event = SSEEvent(data={"overflow": True}, event="overflow")
        success = await connection.send(overflow_event)
        assert success is False

        # Check stats
        stats = connection.get_stats()
        assert stats["dropped_events"] == 1

        # Cleanup
        await manager.disconnect("test-conn-10")
    finally:
        await manager.disconnect("test-conn-10")


@pytest.mark.asyncio
async def test_connection_limit():
    """Test connection limit enforcement"""
    manager = SSEConnectionManager()

    # Store original limit
    original_limit = manager.MAX_CONNECTIONS

    # Clean up any existing connections first
    existing_connections = list(manager._connections.keys())
    for conn_id in existing_connections:
        await manager.disconnect(conn_id)

    try:
        # Set low limit for testing
        manager.MAX_CONNECTIONS = 2

        # Create connections up to limit
        conn1 = await manager.connect(connection_id="test-limit-1")
        conn2 = await manager.connect(connection_id="test-limit-2")
        assert conn1.connection_id == "test-limit-1"
        assert conn2.connection_id == "test-limit-2"

        # Try to exceed limit
        with pytest.raises(InternalException) as exc_info:
            await manager.connect(connection_id="test-limit-3")

        assert "Maximum connections reached" in str(exc_info.value)

        # Cleanup
        await manager.disconnect("test-limit-1")
        await manager.disconnect("test-limit-2")

    finally:
        # Restore original limit
        manager.MAX_CONNECTIONS = original_limit


@pytest.mark.asyncio
async def test_connection_stats():
    """Test connection statistics"""
    manager = SSEConnectionManager()
    connection = await manager.connect(connection_id="test-conn-stats")

    # Send some events
    await connection.send(SSEEvent(data={"test": 1}, id="evt-1"))
    await connection.send(SSEEvent(data={"test": 2}, id="evt-2"))

    # Get stats
    stats = connection.get_stats()

    assert stats["connection_id"] == "test-conn-stats"
    assert stats["queue_size"] == 2
    assert stats["dropped_events"] == 0
    assert stats["is_closed"] is False

    # Cleanup
    await manager.disconnect("test-conn-stats")


@pytest.mark.asyncio
async def test_last_event_id_replays_events_after_id_within_same_scope():
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    publisher = await manager.connect(connection_id="sse-replay-pub", replay_scope="orders")
    await publisher.send(SSEEvent(data={"n": 1}, id="replay-1"))
    await publisher.send(SSEEvent(data={"n": 2}, event="tick"))
    await publisher.send(SSEEvent(data={"n": 3}, id="replay-3"))
    await manager.disconnect("sse-replay-pub")

    resumed = await manager.connect(
        connection_id="sse-replay-sub",
        last_event_id="replay-1",
        replay_scope="orders",
    )
    first = await asyncio.wait_for(resumed._queue.get(), timeout=1.0)
    assert first.id == "replay-3"
    assert resumed._queue.empty()
    await manager.disconnect("sse-replay-sub")


@pytest.mark.asyncio
async def test_last_event_id_disabled_when_replay_scope_omitted():
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    publisher = await manager.connect(connection_id="sse-no-scope-pub")
    await publisher.send(SSEEvent(data={"n": 1}, id="ns-1"))
    await publisher.send(SSEEvent(data={"n": 2}, id="ns-2"))
    await manager.disconnect("sse-no-scope-pub")

    resumed = await manager.connect(connection_id="sse-no-scope-sub", last_event_id="ns-1")
    assert resumed._queue.empty()
    await manager.disconnect("sse-no-scope-sub")


@pytest.mark.asyncio
async def test_last_event_id_is_isolated_across_scopes():
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    pub_a = await manager.connect(connection_id="sse-tenant-a", replay_scope="tenant-a")
    await pub_a.send(SSEEvent(data={"secret": "a1"}, id="evt-1"))
    await pub_a.send(SSEEvent(data={"secret": "a2"}, id="evt-2"))
    await manager.disconnect("sse-tenant-a")

    sub_b = await manager.connect(
        connection_id="sse-tenant-b",
        last_event_id="evt-1",
        replay_scope="tenant-b",
    )
    assert sub_b._queue.empty()
    await manager.disconnect("sse-tenant-b")


@pytest.mark.asyncio
async def test_broadcast_scoped_filters_connections_and_records_only_in_scope():
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    conn_a = await manager.connect(connection_id="bcast-a", replay_scope="room-a")
    conn_b = await manager.connect(connection_id="bcast-b", replay_scope="room-b")

    count = await manager.broadcast(SSEEvent(data={"msg": "hi-a"}, id="a-1"), replay_scope="room-a")
    assert count == 1
    evt_a = await asyncio.wait_for(conn_a._queue.get(), timeout=1.0)
    assert evt_a.id == "a-1"
    assert conn_b._queue.empty()

    await manager.broadcast(SSEEvent(data={"msg": "hi-a2"}, id="a-2"), replay_scope="room-a")
    assert [e.id for e in manager.events_after("a-1", scope="room-a")] == ["a-2"]
    assert manager.events_after("a-1", scope="room-b") == []

    await manager.disconnect("bcast-a")
    await manager.disconnect("bcast-b")


@pytest.mark.asyncio
async def test_last_event_id_unknown_does_not_pretend_history():
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    publisher = await manager.connect(connection_id="sse-replay-unknown-pub", replay_scope="live")
    await publisher.send(SSEEvent(data={"n": 1}, id="live-1"))
    await manager.disconnect("sse-replay-unknown-pub")

    resumed = await manager.connect(
        connection_id="sse-replay-unknown-sub",
        last_event_id="missing",
        replay_scope="live",
    )
    assert resumed._queue.empty()
    await manager.disconnect("sse-replay-unknown-sub")


def test_record_event_ignores_missing_id_or_scope_and_bounds_scopes(monkeypatch):
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    manager.record_event(SSEEvent(data={"n": 1}), scope="s1")
    manager.record_event(SSEEvent(data={"n": 1}, id="e1"), scope="")
    assert manager._event_logs == {}
    assert manager.events_after("", scope="s1") == []
    assert manager.events_after("e1", scope="") == []

    monkeypatch.setattr(manager, "EVENT_SCOPE_MAX", 2)
    manager.record_event(SSEEvent(data={"n": 1}, id="e1"), scope="s1")
    manager.record_event(SSEEvent(data={"n": 2}, id="e2"), scope="s2")
    manager.record_event(SSEEvent(data={"n": 3}, id="e3"), scope="s3")
    assert list(manager._event_logs.keys()) == ["s2", "s3"]
    manager.clear_replay_log("s2")
    assert list(manager._event_logs.keys()) == ["s3"]


@pytest.mark.asyncio
async def test_broadcast_without_scope_does_not_record():
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    await manager.connect(connection_id="sse-bcast-no-scope")
    count = await manager.broadcast(SSEEvent(data={"x": 1}, event="tick", id="no-rec"))
    assert count == 1
    assert manager._event_logs == {}
    await manager.disconnect("sse-bcast-no-scope")


@pytest.mark.asyncio
async def test_last_event_id_replay_stops_when_queue_full(monkeypatch):
    monkeypatch.setattr(SSEConnection, "max_queue_size", classmethod(lambda cls: 1))
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    manager.record_event(SSEEvent(data={"n": 1}, id="full-1"), scope="full")
    manager.record_event(SSEEvent(data={"n": 2}, id="full-2"), scope="full")
    manager.record_event(SSEEvent(data={"n": 3}, id="full-3"), scope="full")

    resumed = await manager.connect(
        connection_id="sse-replay-full-sub",
        last_event_id="full-1",
        replay_scope="full",
    )
    assert resumed._queue.qsize() == 1
    first = resumed._queue.get_nowait()
    assert first.id == "full-2"
    assert resumed._queue.empty()
    await manager.disconnect("sse-replay-full-sub")


@pytest.mark.asyncio
async def test_connect_replaces_existing_id_at_capacity():
    manager = SSEConnectionManager()
    original_limit = manager.MAX_CONNECTIONS
    try:
        manager.MAX_CONNECTIONS = 1
        old_conn = await manager.connect(connection_id="same-id", client_ip="10.0.0.2")
        new_conn = await manager.connect(connection_id="same-id", client_ip="10.0.0.2")
        assert old_conn.is_closed() is True
        assert new_conn.is_closed() is False
        assert manager.get_connection("same-id") is new_conn
    finally:
        manager.MAX_CONNECTIONS = original_limit
        await manager.disconnect("same-id")


@pytest.mark.asyncio
async def test_connection_limit_errors_carry_http_status_and_subclass_internal_exception():
    manager = SSEConnectionManager()
    sentinel = object()
    orig_total_override = manager.__dict__.get("_max_connections_override", sentinel)
    orig_ip_override = manager.__dict__.get("_max_connections_per_ip_override", sentinel)
    try:
        manager.MAX_CONNECTIONS = 1
        manager.MAX_CONNECTIONS_PER_IP = 5
        await manager.connect(connection_id="cap-total-1")
        with pytest.raises(SSEConnectionLimitError) as total_exc:
            await manager.connect(connection_id="cap-total-2")
        assert isinstance(total_exc.value, InternalException)
        assert total_exc.value.status_code == 503

        manager.MAX_CONNECTIONS = 10
        manager.MAX_CONNECTIONS_PER_IP = 1
        await manager.connect(connection_id="cap-ip-1", client_ip="10.0.0.5")
        with pytest.raises(SSEConnectionLimitError) as ip_exc:
            await manager.connect(connection_id="cap-ip-2", client_ip="10.0.0.5")
        assert isinstance(ip_exc.value, InternalException)
        assert ip_exc.value.status_code == 429
    finally:
        await manager.disconnect_all()
        manager.reset()
        if orig_total_override is not sentinel:
            object.__setattr__(manager, "_max_connections_override", orig_total_override)
        if orig_ip_override is not sentinel:
            object.__setattr__(manager, "_max_connections_per_ip_override", orig_ip_override)


@pytest.mark.asyncio
async def test_disconnect_all_closes_all_active_connections():
    manager = SSEConnectionManager()
    c1 = await manager.connect(connection_id="all-1")
    c2 = await manager.connect(connection_id="all-2")
    closed_count = await manager.disconnect_all()
    assert closed_count >= 2
    assert c1.is_closed() is True
    assert c2.is_closed() is True
    assert manager.get_all_connections() == []


@pytest.mark.asyncio
async def test_connect_and_broadcast_atomic_replay_ordering():
    manager = SSEConnectionManager()
    manager.clear_replay_log()
    manager.record_event(SSEEvent(data={"n": 1}, id="atom-1"), scope="atomic")
    manager.record_event(SSEEvent(data={"n": 2}, id="atom-2"), scope="atomic")

    async def delayed_connect():
        return await manager.connect(
            connection_id="atomic-sub",
            last_event_id="atom-1",
            replay_scope="atomic",
        )

    sub, sent = await asyncio.gather(
        delayed_connect(),
        manager.broadcast(SSEEvent(data={"n": 3}, id="atom-3"), replay_scope="atomic"),
    )
    assert sent in (0, 1)

    ids: list[str | None] = []
    while not sub._queue.empty():
        ids.append(sub._queue.get_nowait().id)
    assert ids == ["atom-2", "atom-3"]
    await manager.disconnect("atomic-sub")


def test_sse_config_value_reads_yml_and_handles_missing_or_errors(monkeypatch):
    from types import SimpleNamespace

    from pypepper.common.config import config
    from pypepper.network.http.sse.connection import _sse_config_value

    monkeypatch.setattr(config, "get_yml_config", lambda: None)
    assert _sse_config_value("maxQueueSize", 500) == 500

    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: SimpleNamespace(sse=SimpleNamespace(maxQueueSize=256)),
    )
    assert _sse_config_value("maxQueueSize", 500) == 256
    assert _sse_config_value("missingField", 500) == 500

    monkeypatch.setattr(config, "get_yml_config", lambda: SimpleNamespace())
    assert _sse_config_value("maxQueueSize", 500) == 500


@pytest.mark.asyncio
async def test_sse_connection_blocks_non_positive_queue_dos_and_enforces_none_client_ip_cap(monkeypatch):
    from types import SimpleNamespace

    from pypepper.common.config import config

    manager = SSEConnectionManager()
    sentinel = object()
    orig_ip_override = manager.__dict__.get("_max_connections_per_ip_override", sentinel)
    orig_total_override = manager.__dict__.get("_max_connections_override", sentinel)

    try:
        # Non-positive, bool, infinite, and malformed maxQueueSize values must never produce unbounded Queue(maxsize=0).
        for bad_qsize in (0, -10, False, True, "invalid", float("inf"), float("-inf")):
            monkeypatch.setattr(
                config,
                "get_yml_config",
                lambda q=bad_qsize: SimpleNamespace(sse=SimpleNamespace(maxQueueSize=q)),
            )
            assert SSEConnection.max_queue_size() == SSEConnection.DEFAULT_MAX_QUEUE_SIZE

        # Invalid maxConnectionsPerIP / maxTotalConnections (<0, bool, bad str) safely fall back to defaults.
        monkeypatch.setattr(
            config,
            "get_yml_config",
            lambda: SimpleNamespace(sse=SimpleNamespace(maxConnectionsPerIP=-3, maxTotalConnections=False)),
        )
        assert manager.MAX_CONNECTIONS_PER_IP == manager.DEFAULT_MAX_CONNECTIONS_PER_IP
        assert manager._effective_max_connections() == manager.DEFAULT_MAX_CONNECTIONS

        monkeypatch.setattr(
            config,
            "get_yml_config",
            lambda: SimpleNamespace(sse=SimpleNamespace(maxConnectionsPerIP="bad", maxTotalConnections=-1)),
        )
        assert manager.MAX_CONNECTIONS_PER_IP == manager.DEFAULT_MAX_CONNECTIONS_PER_IP
        assert manager._effective_max_connections() == manager.DEFAULT_MAX_CONNECTIONS

        # client_ip=None (e.g. UDS / stripped transport) MUST still be capped by MAX_CONNECTIONS_PER_IP.
        manager.MAX_CONNECTIONS = 10
        manager.MAX_CONNECTIONS_PER_IP = 2
        c1 = await manager.connect(connection_id="none-ip-1", client_ip=None)
        c2 = await manager.connect(connection_id="none-ip-2", client_ip=None)
        assert c1.context.context.get("client_ip") is None
        assert c2.context.context.get("client_ip") is None
        with pytest.raises(SSEConnectionLimitError) as cap_exc:
            await manager.connect(connection_id="none-ip-3", client_ip=None)
        assert cap_exc.value.status_code == 429
    finally:
        await manager.disconnect_all()
        manager.reset()
        if orig_total_override is not sentinel:
            object.__setattr__(manager, "_max_connections_override", orig_total_override)
        if orig_ip_override is not sentinel:
            object.__setattr__(manager, "_max_connections_per_ip_override", orig_ip_override)


@pytest.mark.asyncio
async def test_sse_connection_closed_send_and_manager_replay_edge_cases():
    manager = SSEConnectionManager()
    c1 = await manager.connect(connection_id="closed-send")
    await manager.disconnect("closed-send")
    assert await c1.send(SSEEvent(data={"ignored": True})) is False

    # Recording/querying with empty event id or empty scope is a safe no-op.
    manager.record_event(SSEEvent(data={"no-id": True}), scope="s1")
    manager.record_event(SSEEvent(data={"no-scope": True}, id="e1"), scope="")
    assert manager.events_after("", scope="s1") == []
    assert manager.events_after("e1", scope="") == []
    # Disconnecting an already-closed connection instance does not throw.
    c2 = await manager.connect(connection_id="expected-closed")
    await manager.disconnect("expected-closed")
    await manager.disconnect("expected-closed", expected=c2)


if __name__ == "__main__":
    pytest.main()
