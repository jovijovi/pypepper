"""Unit tests for SQL job-store payload JSON helpers and schema migrate."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from pypepper.scheduler.store import sql as sql_mod


def test_dumps_payload_none_and_dict():
    assert sql_mod._dumps_payload(None) is None
    assert json.loads(sql_mod._dumps_payload({"a": 1}) or "") == {"a": 1}


def test_loads_payload_empty_dict_and_non_dict():
    assert sql_mod._loads_payload(None) is None
    assert sql_mod._loads_payload("") is None
    assert sql_mod._loads_payload(json.dumps({"k": "v"})) == {"k": "v"}
    assert sql_mod._loads_payload(json.dumps([1, 2])) is None


def test_ensure_schema_returns_when_table_missing(monkeypatch):
    engine = MagicMock()
    inspector = MagicMock()
    inspector.get_table_names.return_value = []
    monkeypatch.setattr(sql_mod, "inspect", lambda _engine: inspector)
    monkeypatch.setattr(sql_mod._metadata, "create_all", lambda _engine: None)

    sql_mod._ensure_schema(engine)

    inspector.get_columns.assert_not_called()
    engine.begin.assert_not_called()


def test_ensure_schema_adds_payload_column_when_missing(monkeypatch):
    engine = MagicMock()
    conn = MagicMock()
    begin_cm = MagicMock()
    begin_cm.__enter__.return_value = conn
    begin_cm.__exit__.return_value = False
    engine.begin.return_value = begin_cm

    inspector = MagicMock()
    inspector.get_table_names.return_value = [sql_mod.TABLE_NAME]
    inspector.get_columns.return_value = [{"name": "id"}, {"name": "status"}]
    inspector.get_indexes.return_value = [{"name": sql_mod.CHANNEL_INDEX_NAME, "column_names": ["channel_id"]}]
    monkeypatch.setattr(sql_mod, "inspect", lambda _engine: inspector)
    monkeypatch.setattr(sql_mod._metadata, "create_all", lambda _engine: None)

    sql_mod._ensure_schema(engine)

    conn.execute.assert_called_once()
    clause = conn.execute.call_args[0][0]
    assert "payload" in str(getattr(clause, "text", clause)).lower()


def test_engine_from_config_enables_pool_pre_ping(monkeypatch):
    seen_kwargs: list[dict] = []

    def fake_create_engine(uri, **kwargs):
        seen_kwargs.append({"uri": uri, **kwargs})
        return "engine"

    monkeypatch.setattr(sql_mod, "create_engine", fake_create_engine)
    sql_mod._engine_from_config("postgres", uri="postgresql+psycopg://u:p@h/db")
    sql_mod._engine_from_config("postgres", username="u", password="p", host="h", db="db")
    sql_mod._engine_from_config("mysql", uri="mysql+pymysql://u:p@h/db")
    sql_mod._engine_from_config("mysql", username="u", password="p", host="h", db="db")
    assert len(seen_kwargs) == 4
    assert all(call.get("pool_pre_ping") is True for call in seen_kwargs)


def test_ensure_schema_migrates_legacy_index_without_polluting_metadata():
    from sqlalchemy import create_engine, inspect, text

    legacy_engine = create_engine("sqlite:///:memory:")
    with legacy_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE scheduler_jobs ("
                "id VARCHAR(36) PRIMARY KEY, category VARCHAR(255), "
                "channel_id VARCHAR(255) NOT NULL, status VARCHAR(64) NOT NULL, "
                "created VARCHAR(64) NOT NULL, updated VARCHAR(64) NOT NULL, "
                "workflow_count INT NOT NULL DEFAULT 0, version INT NOT NULL DEFAULT 1)"
            )
        )

    before_index_count = len(sql_mod.scheduler_jobs.indexes)
    sql_mod._ensure_schema(legacy_engine)
    assert len(sql_mod.scheduler_jobs.indexes) == before_index_count

    insp = inspect(legacy_engine)
    assert "payload" in {c["name"] for c in insp.get_columns(sql_mod.TABLE_NAME)}
    idx_names = {idx["name"] for idx in insp.get_indexes(sql_mod.TABLE_NAME)}
    assert sql_mod.CHANNEL_INDEX_NAME in idx_names
    assert sql_mod.LIST_INDEX_NAME in idx_names

    # A fresh engine created afterwards in the same process must not hit duplicate-index errors.
    fresh_engine = create_engine("sqlite:///:memory:")
    sql_mod._ensure_schema(fresh_engine)
    fresh_idx_names = {idx["name"] for idx in inspect(fresh_engine).get_indexes(sql_mod.TABLE_NAME)}
    assert sql_mod.CHANNEL_INDEX_NAME in fresh_idx_names
    assert sql_mod.LIST_INDEX_NAME in fresh_idx_names
    legacy_engine.dispose()
    fresh_engine.dispose()


def test_sql_job_store_ensure_schema_false_skips_ddl_and_uses_mysql_longtext(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.dialects import mysql as mysql_dialect

    engine = create_engine("sqlite:///:memory:")
    monkeypatch.setattr(sql_mod, "_engine_from_config", lambda backend, **kw: engine)
    ensure_calls: list[object] = []
    monkeypatch.setattr(sql_mod, "_ensure_schema", lambda eng: ensure_calls.append(eng))

    store = sql_mod.SqlJobStore("mysql", uri="sqlite:///:memory:", ensure_schema=False)
    assert ensure_calls == []
    compiled_mysql = sql_mod.scheduler_jobs.c.payload.type.compile(dialect=mysql_dialect.dialect())
    assert compiled_mysql.upper() == "LONGTEXT"
    store.close()


def test_sql_job_store_dispose_close_and_context_manager(monkeypatch):
    from sqlalchemy import create_engine

    engine = create_engine("sqlite:///:memory:")
    disposed = {"count": 0}
    orig_dispose = engine.dispose

    def tracked_dispose():
        disposed["count"] += 1
        orig_dispose()

    engine.dispose = tracked_dispose  # type: ignore[method-assign]
    monkeypatch.setattr(sql_mod, "_engine_from_config", lambda backend, **kw: engine)

    with sql_mod.SqlJobStore("postgres", uri="sqlite:///:memory:") as store:
        assert store is not None
    assert disposed["count"] == 1
    store.close()
    assert disposed["count"] == 2


def test_ensure_schema_upgrades_mysql_legacy_text_payload_to_longtext_and_adds_global_index(monkeypatch):
    from sqlalchemy.dialects import mysql as mysql_dialect

    executed: list[str] = []
    created_indexes: list[str] = []

    engine = MagicMock()
    engine.dialect.name = "mysql"
    conn = MagicMock()

    def _capture_execute(clause, *_args, **_kwargs):
        executed.append(str(getattr(clause, "text", clause)))

    conn.execute.side_effect = _capture_execute
    begin_cm = MagicMock()
    begin_cm.__enter__.return_value = conn
    begin_cm.__exit__.return_value = False
    engine.begin.return_value = begin_cm

    inspector = MagicMock()
    inspector.get_table_names.return_value = [sql_mod.TABLE_NAME]
    inspector.get_columns.return_value = [
        {"name": "id", "type": "VARCHAR(36)"},
        {"name": "payload", "type": mysql_dialect.TEXT()},
    ]
    inspector.get_indexes.return_value = [
        {"name": sql_mod.CHANNEL_INDEX_NAME, "column_names": ["channel_id"]},
        {"name": sql_mod.LIST_INDEX_NAME, "column_names": ["channel_id", "created", "id"]},
    ]
    monkeypatch.setattr(sql_mod, "inspect", lambda _engine: inspector)
    monkeypatch.setattr(sql_mod._metadata, "create_all", lambda _engine: None)
    monkeypatch.setattr(
        sql_mod._global_list_index,
        "create",
        lambda _eng, checkfirst=True: created_indexes.append(sql_mod.GLOBAL_LIST_INDEX_NAME),
    )

    sql_mod._ensure_schema(engine)

    assert any("MODIFY COLUMN payload LONGTEXT" in stmt for stmt in executed)
    assert created_indexes == [sql_mod.GLOBAL_LIST_INDEX_NAME]


def test_sql_put_retries_on_mysql_1213_deadlock_and_reraises_other_errors(monkeypatch):
    from datetime import UTC, datetime

    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.exc import OperationalError

    from pypepper.scheduler.status import Status
    from pypepper.scheduler.store.interfaces import JobRecord

    engine = create_engine("sqlite:///:memory:")
    monkeypatch.setattr(sql_mod, "_engine_from_config", lambda backend, **kw: engine)
    store = sql_mod.SqlJobStore("mysql", uri="sqlite:///:memory:")
    now = datetime.now(UTC).isoformat()
    rec = JobRecord(
        id="dl-1",
        category="c",
        channel_id="ch",
        status=Status.SCHEDULED.value,
        created=now,
        updated=now,
        workflow_count=0,
        version=1,
    )
    assert store.put(rec) is True

    class _Orig1213(Exception):
        def __init__(self) -> None:
            self.args = (1213, "Deadlock found")

    class _OrigOther(Exception):
        def __init__(self) -> None:
            self.args = (2006, "MySQL server has gone away")

    calls = {"n": 0}
    orig_update = sql_mod._update_if_allowed

    def _deadlock_once(conn, rid, values, may_replace):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("UPDATE", {}, _Orig1213())
        return orig_update(conn, rid, values, may_replace)

    monkeypatch.setattr(sql_mod, "_update_if_allowed", _deadlock_once)
    upd = JobRecord(
        id="dl-1",
        category="c",
        channel_id="ch",
        status=Status.IN_PROGRESS.value,
        created=now,
        updated=now,
        workflow_count=0,
        version=1,
    )
    assert store.put(upd) is True
    assert calls["n"] == 2

    # Outer INSERT path also retries MySQL 1213 deadlock, whereas non-1213 propagates immediately.
    orig_begin = engine.begin
    insert_1213_calls = {"n": 0}

    def _insert_deadlock_once():
        insert_1213_calls["n"] += 1
        if insert_1213_calls["n"] == 1:
            raise OperationalError("INSERT", {}, _Orig1213())
        return orig_begin()

    monkeypatch.setattr(engine, "begin", _insert_deadlock_once)
    assert (
        store.put(
            JobRecord(
                id="dl-2",
                category="c",
                channel_id="ch",
                status=Status.SCHEDULED.value,
                created=now,
                updated=now,
                workflow_count=0,
                version=1,
            )
        )
        is True
    )
    assert insert_1213_calls["n"] == 2

    insert_error_calls = {"n": 0}

    def _insert_other_error():
        insert_error_calls["n"] += 1
        raise OperationalError("INSERT", {}, _OrigOther())

    monkeypatch.setattr(engine, "begin", _insert_other_error)
    with pytest.raises(OperationalError):
        store.put(rec)
    assert insert_error_calls["n"] == 1

    monkeypatch.setattr(engine, "begin", orig_begin)
    monkeypatch.setattr(
        sql_mod,
        "_update_if_allowed",
        lambda *_a, **_kw: (_ for _ in ()).throw(OperationalError("UPDATE", {}, _OrigOther())),
    )
    with pytest.raises(OperationalError):
        store.put(upd)
    store.close()
