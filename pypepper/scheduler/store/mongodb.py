"""MongoDB JobStore backed by thread-safe PyMongo Collection handles."""

from __future__ import annotations

from collections.abc import Mapping
from threading import Lock
from typing import Any
from weakref import WeakValueDictionary

from mongoengine import DictField, Document, IntField, StringField, disconnect
from mongoengine import connect as mongo_connect
from mongoengine.connection import get_db
from pymongo.errors import DuplicateKeyError

from pypepper.helper.db import mongodb as mongodb_helper
from pypepper.helper.db.uri import validate_port, validate_uri
from pypepper.scheduler.store.interfaces import IJobStore, JobRecord, validate_list_pagination
from pypepper.scheduler.store.lifecycle import existing_statuses_put_may_replace

_DEFAULT_ALIAS = "pypepper_scheduler_jobs"
COLLECTION_NAME = "scheduler_jobs"
LIST_INDEX_NAME = "idx_scheduler_jobs_channel_created_id"
GLOBAL_LIST_INDEX_NAME = "idx_scheduler_jobs_created_id"
_ACTIVE_LOCK = Lock()
_ACTIVE_STORES: WeakValueDictionary[str, MongoJobStore] = WeakValueDictionary()


def _disconnect_alias(alias: str) -> None:
    """Disconnect a mongoengine alias, ignoring missing-alias errors cleanly."""
    try:
        disconnect(alias=alias)
    except Exception as exc:
        from pypepper.common.log import log

        log_msg = str(exc).lower()
        # Only treat missing-alias as benign; never match bare "alias" alone.
        benign = (
            "not been created" in log_msg
            or "has not been defined" in log_msg
            or ("does not exist" in log_msg and "alias" in log_msg)
        )
        if benign:
            log.debug(f"MongoJobStore disconnect({alias}) skipped: {exc}")
        else:
            log.error(f"MongoJobStore disconnect({alias}) failed: {exc}")
            raise


class SchedulerJobDoc(Document):
    """Schema reference document for ``scheduler_jobs`` (CRUD uses PyMongo directly)."""

    meta = {
        "collection": COLLECTION_NAME,
        "strict": False,
        "db_alias": _DEFAULT_ALIAS,
    }

    id = StringField(primary_key=True)
    category = StringField(null=True)
    channel_id = StringField(required=True)
    status = StringField(required=True)
    created = StringField(required=True)
    updated = StringField(required=True)
    workflow_count = IntField(default=0)
    version = IntField(default=1)
    payload = DictField(null=True)


def _dict_to_record(doc: Mapping[str, Any]) -> JobRecord:
    raw_payload = doc.get("payload")
    return JobRecord(
        id=str(doc["_id"]),
        category=doc.get("category"),
        channel_id=str(doc["channel_id"]),
        status=str(doc["status"]),
        created=str(doc["created"]),
        updated=str(doc["updated"]),
        workflow_count=int(doc.get("workflow_count") or 0),
        version=int(doc.get("version") or 1),
        payload=dict(raw_payload) if isinstance(raw_payload, Mapping) and raw_payload else None,
    )


def build_mongo_config(**kwargs: Any) -> mongodb_helper.Config:
    """Validate and normalize MongoJobStore configuration before mutating active aliases."""
    raw_port = kwargs.get("port")
    if raw_port is None:
        port = 27017
    elif isinstance(raw_port, bool):
        raise ValueError(f"invalid port: {raw_port!r}")
    else:
        try:
            port = validate_port(int(raw_port))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid port: {raw_port!r}") from exc

    raw_alias = kwargs.get("alias")
    if raw_alias is None:
        alias = _DEFAULT_ALIAS
    elif not isinstance(raw_alias, str) or not raw_alias.strip():
        raise ValueError("invalid mongodb alias")
    else:
        alias = raw_alias

    raw_uri = kwargs.get("uri")
    if raw_uri is not None and raw_uri != "":
        uri: str | None = validate_uri(raw_uri, backend="mongodb", allowed_schemes=("mongodb", "mongodb+srv"))
    else:
        uri = None

    cfg = mongodb_helper.Config(
        uri=uri,
        username=kwargs.get("username"),
        password=kwargs.get("password"),
        host=kwargs.get("host"),
        port=port,
        db=kwargs.get("db"),
        auth_source=kwargs.get("auth_source") or "admin",
        uuid_representation=kwargs.get("uuid_representation") or "standard",
        alias=alias,
    )
    if not cfg.uri and not (cfg.username and cfg.password and cfg.host and cfg.db):
        raise ValueError("mongodb job store requires uri=... or username, password, host, and db")
    return cfg


class MongoJobStore(IJobStore):
    """Upsert job snapshots into MongoDB collection ``scheduler_jobs``."""

    def __init__(self, *, _config: mongodb_helper.Config | None = None, **kwargs: Any) -> None:
        cfg = _config if _config is not None else build_mongo_config(**kwargs)
        self._alias: str = cfg.alias
        self._closed = False

        with _ACTIVE_LOCK:
            prev = _ACTIVE_STORES.get(self._alias)
            if prev is not None and not prev._closed:
                raise RuntimeError(
                    f"MongoJobStore alias={self._alias!r} is already active; "
                    "call close() first or pass a distinct alias"
                )
            _disconnect_alias(self._alias)
            if cfg.uri:
                mongo_connect(
                    host=cfg.uri,
                    alias=self._alias,
                    uuidRepresentation=cfg.uuid_representation,
                )
            else:
                mongo_connect(
                    username=cfg.username,
                    password=cfg.password,
                    host=cfg.host,
                    port=cfg.port,
                    db=cfg.db,
                    authentication_source=cfg.auth_source,
                    alias=self._alias,
                    uuidRepresentation=cfg.uuid_representation,
                )
            # Lazily resolved, instance-local PyMongo Collection handle (thread-safe across aliases;
            # avoids mongoengine.switch_db mutating class-level Document._meta["db_alias"]).
            self._collection_lock = Lock()
            self._collection: Any = None
            _ACTIVE_STORES[self._alias] = self

    def _get_collection(self) -> Any:
        lock = getattr(self, "_collection_lock", None)
        if lock is None:
            if getattr(self, "_closed", False):
                raise RuntimeError(f"MongoJobStore alias={self._alias!r} is closed")
            return self._collection
        with lock:
            if getattr(self, "_closed", False):
                raise RuntimeError(f"MongoJobStore alias={self._alias!r} is closed")
            if self._collection is None:
                collection = get_db(self._alias)[COLLECTION_NAME]
                collection.create_index(
                    [("channel_id", 1), ("created", 1), ("_id", 1)],
                    name=LIST_INDEX_NAME,
                )
                collection.create_index(
                    [("created", 1), ("_id", 1)],
                    name=GLOBAL_LIST_INDEX_NAME,
                )
                self._collection = collection
            return self._collection

    def close(self) -> None:
        """Disconnect this store's MongoDB alias cleanly (idempotent)."""
        if getattr(self, "_closed", False):
            return
        with _ACTIVE_LOCK:
            if getattr(self, "_closed", False):
                return
            self._closed = True
            lock = getattr(self, "_collection_lock", None)
            if lock is not None:
                with lock:
                    self._collection = None
            else:
                self._collection = None
            if _ACTIVE_STORES.get(self._alias) is self:
                _ACTIVE_STORES.pop(self._alias, None)
                _disconnect_alias(self._alias)

    def dispose(self) -> None:
        """Release MongoDB alias resources cleanly (alias for ``close()``)."""
        self.close()

    def __enter__(self) -> MongoJobStore:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def put(self, record: JobRecord) -> bool:
        collection = self._get_collection()
        next_version = record.version + 1
        set_fields = {
            "category": record.category,
            "channel_id": record.channel_id,
            "status": record.status,
            "updated": record.updated,
            "workflow_count": record.workflow_count,
            "version": next_version,
            "payload": record.payload,
        }
        allowed = list(existing_statuses_put_may_replace(record.status))
        filt = {"_id": record.id, "status": {"$in": allowed}, "version": record.version}
        result = collection.update_one(filt, {"$set": set_fields}, upsert=False)
        if result.matched_count:
            return True
        doc = {
            "_id": record.id,
            "category": record.category,
            "channel_id": record.channel_id,
            "status": record.status,
            "created": record.created,
            "updated": record.updated,
            "workflow_count": record.workflow_count,
            "version": record.version,
            "payload": record.payload,
        }
        try:
            collection.insert_one(doc)
            return True
        except DuplicateKeyError as dke:
            # Concurrent first-insert, fence skip, or version conflict.
            from pypepper.common.log import log

            retry = collection.update_one(filt, {"$set": set_fields}, upsert=False)
            if retry.matched_count:
                log.warn(f"MongoJobStore.put DuplicateKeyError retry $set-only: id={record.id}")
                return True
            existing = collection.find_one({"_id": record.id})
            if existing is None:
                raise RuntimeError(
                    f"MongoJobStore.put: document missing after DuplicateKeyError (id={record.id})"
                ) from dke
            log.debug(
                f"MongoJobStore.put skipped: id={record.id}, "
                f"attempted={record.status}, durable={existing.get('status')}"
            )
            return False

    def get(self, job_id: str) -> JobRecord | None:
        doc = self._get_collection().find_one({"_id": job_id})
        if doc is None:
            return None
        return _dict_to_record(doc)

    def delete(self, job_id: str) -> None:
        self._get_collection().delete_one({"_id": job_id})

    def list(
        self,
        channel_id: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[JobRecord]:
        validate_list_pagination(limit, offset)
        if limit == 0:
            return []
        query = {"channel_id": channel_id} if channel_id is not None else {}
        cursor = self._get_collection().find(query).sort([("created", 1), ("_id", 1)])
        if offset > 0:
            cursor = cursor.skip(offset)
        if limit is not None:
            cursor = cursor.limit(limit)
        return [_dict_to_record(doc) for doc in cursor]

    def clear(self) -> None:
        self._get_collection().delete_many({})
