"""Unit tests for MongoJobStore.put DuplicateKeyError retry path."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pymongo.errors import DuplicateKeyError

from pypepper.scheduler.status import Status
from pypepper.scheduler.store.interfaces import JobRecord
from pypepper.scheduler.store.mongodb import MongoJobStore


def _record(*, job_id: str = "dup-1") -> JobRecord:
    return JobRecord(
        id=job_id,
        category="c",
        channel_id="ch",
        status=Status.SCHEDULED.value,
        created="t0",
        updated="t1",
        workflow_count=1,
        version=1,
    )


def _patch_collection(collection: MagicMock) -> MongoJobStore:
    store = object.__new__(MongoJobStore)
    store._alias = "test-alias"
    store._collection = collection
    return store


def test_mongo_put_inserts_when_absent():
    collection = MagicMock()
    collection.update_one.return_value = SimpleNamespace(matched_count=0)
    collection.insert_one.return_value = SimpleNamespace(inserted_id="dup-1")

    store = _patch_collection(collection)
    assert store.put(_record()) is True
    collection.insert_one.assert_called_once()
    assert collection.update_one.call_count == 1
    assert collection.update_one.call_args.kwargs.get("upsert") is False


def test_mongo_put_retries_set_only_on_duplicate_key():
    calls: list[tuple[dict, dict, bool]] = []

    def fake_update_one(filter_, update, upsert=False):
        calls.append((filter_, update, upsert))
        if len(calls) == 1:
            return SimpleNamespace(matched_count=0)
        return SimpleNamespace(matched_count=1)

    collection = MagicMock()
    collection.update_one.side_effect = fake_update_one
    collection.insert_one.side_effect = DuplicateKeyError("E11000 duplicate key")

    store = _patch_collection(collection)
    assert store.put(_record()) is True

    assert collection.insert_one.call_count == 1
    inserted = collection.insert_one.call_args.args[0]
    assert inserted["_id"] == "dup-1"
    assert inserted["created"] == "t0"
    assert len(calls) == 2
    assert calls[0][2] is False
    assert calls[0][0]["_id"] == "dup-1"
    assert "$in" in calls[0][0]["status"]
    assert calls[1][2] is False
    assert calls[0][0]["version"] == 1
    assert calls[1][1] == {
        "$set": {
            "category": "c",
            "channel_id": "ch",
            "status": Status.SCHEDULED.value,
            "updated": "t1",
            "workflow_count": 1,
            "version": 2,
            "payload": None,
        }
    }
    assert "created" not in calls[1][1]["$set"]


def test_mongo_put_raises_if_missing_after_duplicate_key():
    collection = MagicMock()
    collection.update_one.return_value = SimpleNamespace(matched_count=0)
    collection.insert_one.side_effect = DuplicateKeyError("E11000")
    collection.find_one.return_value = None

    store = _patch_collection(collection)
    with pytest.raises(RuntimeError, match="missing after DuplicateKeyError"):
        store.put(_record(job_id="gone"))


def test_mongo_put_skips_downgrade_after_duplicate_key():
    collection = MagicMock()
    collection.update_one.return_value = SimpleNamespace(matched_count=0)
    collection.insert_one.side_effect = DuplicateKeyError("E11000")
    collection.find_one.return_value = {"_id": "ahead", "status": Status.COMPLETED.value}

    store = _patch_collection(collection)
    assert store.put(_record(job_id="ahead")) is False
    collection.find_one.assert_called_once_with({"_id": "ahead"})


def test_mongo_init_forwards_uuid_representation_and_caches_collection(monkeypatch):
    captured: list[dict] = []
    fake_col = MagicMock()
    fake_db = {"scheduler_jobs": fake_col}

    monkeypatch.setattr("pypepper.scheduler.store.mongodb.disconnect", lambda alias: None)
    monkeypatch.setattr(
        "pypepper.scheduler.store.mongodb.mongo_connect",
        lambda **kwargs: captured.append(kwargs),
    )
    monkeypatch.setattr("pypepper.scheduler.store.mongodb.get_db", lambda alias: fake_db)

    store = MongoJobStore(uri="mongodb://u:p@localhost:27017/db", alias="custom-a", uuid_representation="pythonLegacy")
    try:
        assert store._get_collection() is fake_col
        assert store._get_collection() is fake_col
        assert fake_col.create_index.call_count == 2
        fake_col.create_index.assert_any_call(
            [("channel_id", 1), ("created", 1), ("_id", 1)],
            name="idx_scheduler_jobs_channel_created_id",
        )
        fake_col.create_index.assert_any_call(
            [("created", 1), ("_id", 1)],
            name="idx_scheduler_jobs_created_id",
        )
        assert captured[-1]["uuidRepresentation"] == "pythonLegacy"
        assert captured[-1]["alias"] == "custom-a"
    finally:
        store.close()


def test_mongo_store_concurrent_aliases_are_isolated():
    from concurrent.futures import ThreadPoolExecutor

    class _FakeCol:
        def __init__(self) -> None:
            self.docs: dict[str, dict] = {}

        def update_one(self, filt, update, upsert=False):
            doc = self.docs.get(filt["_id"])
            if doc and doc["status"] in filt["status"]["$in"] and doc["version"] == filt["version"]:
                doc.update(update["$set"])
                return SimpleNamespace(matched_count=1)
            return SimpleNamespace(matched_count=0)

        def insert_one(self, doc):
            if doc["_id"] in self.docs:
                raise DuplicateKeyError("dup")
            self.docs[doc["_id"]] = dict(doc)

        def find_one(self, filt):
            return self.docs.get(filt["_id"])

    store_a = _patch_collection(_FakeCol())  # type: ignore[arg-type]
    store_b = _patch_collection(_FakeCol())  # type: ignore[arg-type]

    def _write_a(i: int) -> None:
        store_a.put(_record(job_id=f"a-{i}"))

    def _write_b(i: int) -> None:
        store_b.put(_record(job_id=f"b-{i}"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_write_a, i) for i in range(25)] + [pool.submit(_write_b, i) for i in range(25)]
        for f in futs:
            f.result()

    assert store_a.get("a-0") is not None
    assert store_a.get("b-0") is None
    assert store_b.get("b-0") is not None
    assert store_b.get("a-0") is None
