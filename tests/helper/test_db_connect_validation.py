"""Validation and -O safety for helper.db connectors."""

import pytest

from pypepper.helper.db import mongodb, mysql, postgres
from pypepper.helper.db.uri import build_mysql_uri, build_postgres_uri


@pytest.mark.parametrize(
    ("mod", "kwargs", "match"),
    [
        (postgres, {"username": None, "password": "p", "host": "h", "db": "d"}, "username"),
        (postgres, {"username": "u", "password": None, "host": "h", "db": "d"}, "password"),
        (postgres, {"username": "u", "password": "p", "host": None, "db": "d"}, "host"),
        (postgres, {"username": "u", "password": "p", "host": "h", "db": None}, "db"),
        (mysql, {"username": None, "password": "p", "host": "h", "db": "d"}, "username"),
        (mysql, {"username": "u", "password": None, "host": "h", "db": "d"}, "password"),
        (mysql, {"username": "u", "password": "p", "host": None, "db": "d"}, "host"),
        (mysql, {"username": "u", "password": "p", "host": "h", "db": None}, "db"),
    ],
)
def test_connect_raises_value_error_for_missing_fields(mod, kwargs, match):
    with pytest.raises(ValueError, match=match):
        mod.connect(mod.Config(**kwargs))


def test_postgres_connect_rejects_none_config():
    with pytest.raises(ValueError, match="database config"):
        postgres.connect(None)  # type: ignore[arg-type]


def test_mysql_connect_rejects_none_config():
    with pytest.raises(ValueError, match="database config"):
        mysql.connect(None)  # type: ignore[arg-type]


def test_mysql_ping_rejects_none_engine():
    with pytest.raises(ValueError, match="engine"):
        mysql.ping(None)  # type: ignore[arg-type]


def test_postgres_ping_rejects_none_engine():
    with pytest.raises(ValueError, match="engine"):
        postgres.ping(None)  # type: ignore[arg-type]


def test_mongodb_connect_rejects_none_config():
    with pytest.raises(ValueError, match="database config"):
        mongodb.connect(None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("mod", "builder", "kwargs"),
    [
        (
            postgres,
            build_postgres_uri,
            {
                "username": "u@x",
                "password": "p#ass:w/ord",
                "host": "localhost",
                "port": 5432,
                "db": "app",
            },
        ),
        (
            mysql,
            build_mysql_uri,
            {
                "username": "u:ser",
                "password": "p@ss/word",
                "host": "127.0.0.1",
                "port": 3306,
                "db": "app",
                "charset": "utf8mb4",
            },
        ),
    ],
)
def test_connect_passes_quoted_uri_to_create_engine(monkeypatch, mod, builder, kwargs):
    captured: list[str] = []

    class _FakeEngine:
        def connect(self):
            return "conn"

    def fake_create_engine(uri, *args, **kw):
        captured.append(uri)
        return _FakeEngine()

    monkeypatch.setattr(mod, "create_engine", fake_create_engine)
    assert mod.connect(mod.Config(**kwargs)) == "conn"
    assert captured == [builder(**kwargs)]


def test_public_reexports():
    from pypepper.common.config import config
    from pypepper.common.log import log
    from pypepper.event import Event, new
    from pypepper.fsm import FSM, State
    from pypepper.helper import mysql as helper_mysql
    from pypepper.network.http.sse import require_sse_api_key
    from pypepper.scheduler import Job, Status, setup_from_config

    assert config is not None
    assert log is not None
    assert Job is not None
    assert Status.UNKNOWN.value == "Unknown"
    assert callable(setup_from_config)
    assert FSM is not None
    assert State is not None
    assert Event is not None
    assert callable(new)
    assert helper_mysql is not None
    assert callable(require_sse_api_key)


@pytest.mark.parametrize("driver", ["postgres", "mysql"])
def test_helper_valueerror_survives_optimize(driver: str):
    """Missing discrete fields must raise ValueError even under PYTHONOPTIMIZE."""
    from tests.support.optimize import assert_valueerror_under_optimize

    assert_valueerror_under_optimize(
        f"from pypepper.helper.db import {driver}; "
        f"{driver}.connect({driver}.Config(username='u', password='p', host='h', db=None))",
        "db",
    )


@pytest.mark.parametrize("mod", [postgres, mysql])
def test_ping_executes_select_one_and_handles_closed_or_error(mod):
    from sqlalchemy.exc import OperationalError

    class _FakeConn:
        def __init__(self, *, closed: bool = False, in_tx: bool = False, fail: bool = False) -> None:
            self.closed = closed
            self._in_tx = in_tx
            self._fail = fail
            self.executed: list[str] = []
            self.rollbacks = 0

        def in_transaction(self) -> bool:
            return self._in_tx

        def execute(self, stmt):
            self.executed.append(str(stmt))
            # SQLAlchemy 2.x autobegins a transaction before cursor execution.
            self._in_tx = True
            if self._fail:
                raise OperationalError("SELECT 1", {}, Exception("connection lost"))

        def rollback(self) -> None:
            self.rollbacks += 1
            self._in_tx = False

    # Closed connection returns False without executing anything.
    closed_conn = _FakeConn(closed=True)
    assert mod.ping(closed_conn) is False
    assert closed_conn.executed == []

    # Healthy idle connection runs SELECT 1 and rolls back the autobegin transaction.
    ok_conn = _FakeConn(closed=False, in_tx=False)
    assert mod.ping(ok_conn) is True
    assert ok_conn.executed == ["SELECT 1"]
    assert ok_conn.rollbacks == 1
    assert ok_conn.in_transaction() is False

    # Healthy connection already inside a caller transaction does not roll back.
    in_tx_conn = _FakeConn(closed=False, in_tx=True)
    assert mod.ping(in_tx_conn) is True
    assert in_tx_conn.executed == ["SELECT 1"]
    assert in_tx_conn.rollbacks == 0
    assert in_tx_conn.in_transaction() is True

    # Broken network connection returns False AND rolls back its autobegin transaction.
    broken_conn = _FakeConn(closed=False, fail=True)
    assert mod.ping(broken_conn) is False
    assert broken_conn.executed == ["SELECT 1"]
    assert broken_conn.rollbacks == 1
    assert broken_conn.in_transaction() is False


@pytest.mark.parametrize("mod", [postgres, mysql])
def test_ping_closes_cursor_result(mod):
    class _Result:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    result = _Result()

    class _Conn:
        closed = False

        def in_transaction(self) -> bool:
            return False

        def execute(self, stmt):
            return result

        def rollback(self) -> None:
            pass

    assert mod.ping(_Conn()) is True  # type: ignore[arg-type]
    assert result.closed is True


@pytest.mark.parametrize(("mod", "scheme"), [(postgres, "postgresql+psycopg"), (mysql, "mysql+pymysql")])
def test_connect_reuses_engine_and_dispose_releases_pool(monkeypatch, mod, scheme: str):
    created: list[object] = []

    class _FakeConn:
        def __init__(self, engine: object) -> None:
            self.engine = engine
            self.closed = False
            self.close_calls = 0

        def close(self) -> None:
            self.closed = True
            self.close_calls += 1

    class _FakeEngine:
        def __init__(self, uri: str) -> None:
            self.uri = uri
            self.disposed = 0

        def connect(self) -> _FakeConn:
            return _FakeConn(self)

        def dispose(self) -> None:
            self.disposed += 1

    def fake_create_engine(uri: str, *args, **kwargs):
        assert kwargs.get("pool_pre_ping") is True
        eng = _FakeEngine(uri)
        created.append(eng)
        return eng

    monkeypatch.setattr(mod, "create_engine", fake_create_engine)
    cfg = mod.Config(uri=f"{scheme}://u:p@localhost/reuse_db")

    conn1 = mod.connect(cfg)
    conn2 = mod.connect(cfg)
    assert len(created) == 1
    assert conn1 is not conn2

    mod.close(conn1)
    assert conn1.closed is True
    assert created[0].disposed == 0  # type: ignore[attr-defined]

    # dispose(conn) after close(conn) MUST still evict the cached Engine so reconnect opens fresh.
    mod.dispose(conn1)
    assert created[0].disposed == 1  # type: ignore[attr-defined]

    # Reconnecting after dispose creates a fresh Engine instead of returning a disposed pool.
    conn3 = mod.connect(cfg)
    assert len(created) == 2

    # Cross-backend disposal must raise ValueError rather than corrupting the other backend's cache.
    other_mod = mysql if mod is postgres else postgres
    with pytest.raises(ValueError, match="belongs to backend"):
        other_mod.dispose(conn3)
    assert created[1].disposed == 0  # type: ignore[attr-defined]

    mod.close()  # no-arg close disposes remaining backend pools
    assert created[1].disposed == 1  # type: ignore[attr-defined]
    assert conn2.closed is False
    assert conn3.closed is False


@pytest.mark.parametrize(
    ("mod", "bad_uri"),
    [
        (postgres, "mysql+pymysql://u:p@localhost/app"),
        (mysql, "postgresql+psycopg://u:p@localhost/app"),
        (postgres, "postgresql+psycopg://u:p@localhost/app\r\n"),
        (postgres, "postgresql+psycopg://u:p@localhost/my db"),
        (mysql, " mysql+pymysql://u:p@localhost/app"),
        (postgres, "   "),
        (mysql, False),
        (postgres, 0),
        (postgres, 123),
    ],
)
def test_connect_rejects_mismatched_or_malformed_cfg_uri(mod, bad_uri):
    with pytest.raises(ValueError, match="uri"):
        mod.connect(mod.Config(uri=bad_uri, username="u", password="p", host="localhost", db="app"))


def test_validate_configured_uri_custom_backend_checks_control_chars():
    from pypepper.helper.db._sql import validate_configured_uri

    assert validate_configured_uri("sqlite", "sqlite:///app.db") == "sqlite:///app.db"
    with pytest.raises(ValueError, match="control character"):
        validate_configured_uri("sqlite", "sqlite:///app\n.db")


def test_sql_pool_concurrent_race_factory_replacement_and_meta_cleanup():
    import threading

    from pypepper.helper.db import _sql

    disposed_engines: list[str] = []

    class _Engine:
        def __init__(self, tag: str) -> None:
            self.tag = tag

        def connect(self):
            return _Conn(self)

        def dispose(self) -> None:
            disposed_engines.append(self.tag)

    class _Conn:
        def __init__(self, engine: _Engine) -> None:
            self.engine = engine
            self.closed = False

        def close(self) -> None:
            self.closed = True

    barrier = threading.Barrier(2)

    def racing_factory(uri: str, *args, **kwargs):
        barrier.wait(timeout=2.0)
        return _Engine(f"race-{threading.get_ident()}")

    uri = "postgresql+psycopg://u:p@localhost/race_db"
    conns: list[_Conn] = []
    errors: list[BaseException] = []

    def _worker() -> None:
        try:
            conns.append(_sql.connect_sql("postgres", uri, racing_factory))  # type: ignore[arg-type]
        except BaseException as exc:
            errors.append(exc)

    try:
        threads = [threading.Thread(target=_worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2.0)
        assert errors == []
        assert len(conns) == 2
        assert len(disposed_engines) == 1  # losing candidate engine is disposed cleanly

        # Replacing with a different engine_factory evicts and disposes the stale cached engine.
        def second_factory(u: str, *args, **kwargs):
            return _Engine("second")

        conn2 = _sql.connect_sql("postgres", uri, second_factory)  # type: ignore[arg-type]
        assert conn2.engine.tag == "second"
        assert len(disposed_engines) == 2

        # Disposing by URI or backend when cache already evicted still purges _CONN_META cleanly.
        _sql._ENGINE_CACHE.clear()
        _sql.dispose_sql("postgres", uri)
        assert _sql._CONN_META == {}

        conn3 = _sql.connect_sql("postgres", uri, second_factory)  # type: ignore[arg-type]
        assert id(conn3) in _sql._CONN_META
        _sql._ENGINE_CACHE.clear()
        _sql.dispose_sql("postgres")
        assert _sql._CONN_META == {}
    finally:
        _sql.dispose_all_sql()


def test_sql_close_non_weakref_proxy_checks_cross_backend_and_orphan_engine():
    from pypepper.helper.db import _sql

    class _NoWeakrefProxy:
        __slots__ = ("engine", "closed")

        def __init__(self, engine) -> None:
            self.engine = engine
            self.closed = False

        def close(self) -> None:
            self.closed = True

    class _StandaloneEngine:
        def __init__(self) -> None:
            self.disposed = False

        def connect(self):
            return _NoWeakrefProxy(self)

        def dispose(self) -> None:
            self.disposed = True

    try:
        mysql_eng = _StandaloneEngine()
        mysql_conn = _sql.connect_sql("mysql", "mysql+pymysql://u:p@localhost/nonwr", lambda *_a, **_k: mysql_eng)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="belongs to backend 'mysql'"):
            _sql.close_sql("postgres", mysql_conn, dispose=True)
        assert mysql_eng.disposed is False

        orphan_eng = _StandaloneEngine()
        orphan_conn = _NoWeakrefProxy(orphan_eng)
        _sql.close_sql("postgres", orphan_conn, dispose=True)  # type: ignore[arg-type]
        assert orphan_conn.closed is True
        assert orphan_eng.disposed is True

        no_engine_conn = _NoWeakrefProxy(None)
        _sql.close_sql("postgres", no_engine_conn, dispose=True)  # type: ignore[arg-type]
        assert no_engine_conn.closed is True
    finally:
        _sql.dispose_all_sql()
