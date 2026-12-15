"""Unit tests for MongoJobStore lifecycle, index creation, and alias conflict guards."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from pypepper.scheduler.store.mongodb import LIST_INDEX_NAME, MongoJobStore


def test_mongo_store_close_dispose_and_context_manager(monkeypatch):
    fake_col = MagicMock()
    fake_db = {"scheduler_jobs": fake_col}
    disconnects: list[str] = []

    monkeypatch.setattr("pypepper.scheduler.store.mongodb.disconnect", lambda alias: disconnects.append(alias))
    monkeypatch.setattr("pypepper.scheduler.store.mongodb.mongo_connect", lambda **kwargs: None)
    monkeypatch.setattr("pypepper.scheduler.store.mongodb.get_db", lambda alias: fake_db)

    with MongoJobStore(uri="mongodb://u:p@localhost:27017/db", alias="ctx-alias") as store:
        assert store._get_collection() is fake_col
        fake_col.create_index.assert_called_once_with(
            [("channel_id", 1), ("created", 1), ("_id", 1)],
            name=LIST_INDEX_NAME,
        )

    assert disconnects == ["ctx-alias", "ctx-alias"]
    with pytest.raises(RuntimeError, match="closed"):
        store.get("any")
    store.dispose()
    assert disconnects == ["ctx-alias", "ctx-alias"]


def test_mongo_store_refuses_clobbering_active_alias_until_closed(monkeypatch):
    fake_col = MagicMock()
    fake_db = {"scheduler_jobs": fake_col}
    disconnects: list[str] = []

    monkeypatch.setattr("pypepper.scheduler.store.mongodb.disconnect", lambda alias: disconnects.append(alias))
    monkeypatch.setattr("pypepper.scheduler.store.mongodb.mongo_connect", lambda **kwargs: None)
    monkeypatch.setattr("pypepper.scheduler.store.mongodb.get_db", lambda alias: fake_db)

    first = MongoJobStore(uri="mongodb://u:p@localhost:27017/db", alias="shared-alias")
    try:
        with pytest.raises(RuntimeError, match="already active"):
            MongoJobStore(uri="mongodb://u:p@localhost:27017/db2", alias="shared-alias")
        # First instance remains intact and usable.
        assert first._get_collection() is fake_col
    finally:
        first.close()

    # After closing the first store cleanly, reopening the same alias succeeds.
    second = MongoJobStore(uri="mongodb://u:p@localhost:27017/db2", alias="shared-alias")
    try:
        assert second._get_collection() is fake_col
    finally:
        second.close()
