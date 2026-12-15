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
