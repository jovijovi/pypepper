"""Unit tests for global job store replacement, configure, and reset disposal."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from pypepper.scheduler.store import (
    InMemoryJobStore,
    configure_job_store,
    get_job_store,
    reset_job_store,
    set_job_store,
)
from pypepper.scheduler.store import mongodb as mongo_store_mod


class _DisposableStore(InMemoryJobStore):
    def __init__(self) -> None:
        super().__init__()
        self.disposed = 0

    def dispose(self) -> None:
        self.disposed += 1


class _ClosableStore(InMemoryJobStore):
    def __init__(self) -> None:
        super().__init__()
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def test_set_and_reset_job_store_dispose_replaced_stores():
    reset_job_store()
    try:
        s1 = _DisposableStore()
        set_job_store(s1)
        assert s1.disposed == 0

        # Keeping previous store explicitly opt-in via dispose_previous=False.
        s2 = _ClosableStore()
        set_job_store(s2, dispose_previous=False)
        assert s1.disposed == 0

        set_job_store(s1)
        assert s2.closed == 1
        assert get_job_store() is s1

        reset_job_store()
        assert s1.disposed == 1
    finally:
        reset_job_store()


def test_configure_mongodb_twice_closes_previous_cleanly_after_validation(monkeypatch):
    fake_col = MagicMock()
    fake_db = {"scheduler_jobs": fake_col}
    disconnects: list[str] = []

    monkeypatch.setattr(mongo_store_mod, "disconnect", lambda alias: disconnects.append(alias))
    monkeypatch.setattr(mongo_store_mod, "mongo_connect", lambda **kwargs: None)
    monkeypatch.setattr(mongo_store_mod, "get_db", lambda alias: fake_db)

    reset_job_store()
    try:
        first = configure_job_store("mongodb", uri="mongodb://u:p@localhost:27017/db1")
        # Invalid second call (missing fields, bad uri, or invalid port) must NOT close active first store.
        with pytest.raises(ValueError, match="requires uri"):
            configure_job_store("mongodb", host="localhost")
        with pytest.raises(ValueError, match="uri scheme"):
            configure_job_store("mongodb", uri="http://localhost:27017/db2")
        with pytest.raises(ValueError, match="invalid port"):
            configure_job_store(
                "mongodb",
                username="u",
                password="p",
                host="localhost",
                port="bad",
                db="db2",
            )
        with pytest.raises(ValueError, match="invalid port"):
            configure_job_store(
                "mongodb",
                username="u",
                password="p",
                host="localhost",
                port=True,
                db="db2",
            )
        with pytest.raises(ValueError, match="invalid mongodb alias"):
            configure_job_store("mongodb", uri="mongodb://u:p@localhost:27017/db2", alias="   ")
        with pytest.raises(ValueError, match="invalid mongodb alias"):
            configure_job_store("mongodb", uri="mongodb://u:p@localhost:27017/db2", alias=123)
        assert isinstance(first, mongo_store_mod.MongoJobStore)
        assert first._get_collection() is fake_col

        second = configure_job_store("mongodb", uri="mongodb://u:p@localhost:27017/db2")
        assert isinstance(second, mongo_store_mod.MongoJobStore)
        assert second._get_collection() is fake_col
        with pytest.raises(RuntimeError, match="closed"):
            first.get("any")
    finally:
        reset_job_store()
