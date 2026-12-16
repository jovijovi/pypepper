"""SQLAlchemy JobStore for MySQL and PostgreSQL."""

from __future__ import annotations

import json
from typing import Any, Literal

from sqlalchemy import (
    Column,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    and_,
    create_engine,
    inspect,
    select,
    text,
)
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError, OperationalError

from pypepper.helper.db import mysql, postgres
from pypepper.helper.db.uri import build_mysql_uri, build_postgres_uri
from pypepper.scheduler.store.interfaces import IJobStore, JobRecord, validate_list_pagination
from pypepper.scheduler.store.lifecycle import existing_statuses_put_may_replace

TABLE_NAME = "scheduler_jobs"
CHANNEL_INDEX_NAME = "idx_scheduler_jobs_channel_id"

_metadata = MetaData()

scheduler_jobs = Table(
    TABLE_NAME,
    _metadata,
    Column("id", String(36), primary_key=True),
    Column("category", String(255), nullable=True),
    Column("channel_id", String(255), nullable=False),
    Column("status", String(64), nullable=False),
    Column("created", String(64), nullable=False),
    Column("updated", String(64), nullable=False),
    Column("workflow_count", Integer, nullable=False, default=0),
    Column("version", Integer, nullable=False, default=1),
    Column("payload", Text().with_variant(LONGTEXT(), "mysql"), nullable=True),
)
_channel_index = Index(CHANNEL_INDEX_NAME, scheduler_jobs.c.channel_id)
LIST_INDEX_NAME = "idx_scheduler_jobs_channel_created_id"
_list_index = Index(
    LIST_INDEX_NAME,
    scheduler_jobs.c.channel_id,
    scheduler_jobs.c.created,
    scheduler_jobs.c.id,
)
GLOBAL_LIST_INDEX_NAME = "idx_scheduler_jobs_created_id"
_global_list_index = Index(
    GLOBAL_LIST_INDEX_NAME,
    scheduler_jobs.c.created,
    scheduler_jobs.c.id,
)


def _engine_from_config(backend: Literal["postgres", "mysql"], **kwargs: Any) -> Engine:
    if backend == "postgres":
        cfg = postgres.Config(
            uri=kwargs.get("uri"),
            username=kwargs.get("username"),
            password=kwargs.get("password"),
            host=kwargs.get("host"),
            port=int(kwargs.get("port") or 5432),
            db=kwargs.get("db"),
            sslmode=kwargs.get("sslmode"),
        )
        if cfg.uri:
            uri = cfg.uri
        elif cfg.username and cfg.password and cfg.host and cfg.db:
            uri = build_postgres_uri(
                username=cfg.username,
                password=cfg.password,
                host=cfg.host,
                port=cfg.port,
                db=cfg.db,
                sslmode=cfg.sslmode,
            )
        else:
            raise ValueError("postgres job store requires uri=... or username, password, host, and db")
        return create_engine(uri, pool_pre_ping=True)

    mysql_cfg = mysql.Config(
        uri=kwargs.get("uri"),
        username=kwargs.get("username"),
        password=kwargs.get("password"),
        host=kwargs.get("host"),
        port=int(kwargs.get("port") or 3306),
        db=kwargs.get("db"),
        charset=kwargs.get("charset") or "utf8mb4",
    )
    if mysql_cfg.uri:
        uri = mysql_cfg.uri
    elif mysql_cfg.username and mysql_cfg.password and mysql_cfg.host and mysql_cfg.db:
        uri = build_mysql_uri(
            username=mysql_cfg.username,
            password=mysql_cfg.password,
            host=mysql_cfg.host,
            port=mysql_cfg.port,
            db=mysql_cfg.db,
            charset=mysql_cfg.charset,
        )
    else:
        raise ValueError("mysql job store requires uri=... or username, password, host, and db")
    return create_engine(uri, pool_pre_ping=True)


def _dumps_payload(payload: dict[str, Any] | None) -> str | None:
    if payload is None:
        return None
    return json.dumps(payload)


def _loads_payload(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    loaded = json.loads(raw)
    if isinstance(loaded, dict):
        return loaded
    return None


def _update_if_allowed(
    conn: Connection,
    record_id: str,
    update_values: dict[str, Any],
    may_replace: Any,
) -> bool:
    """True when the gated UPDATE matched a row (skip is 0, not FOUND_ROWS no-op)."""
    result = conn.execute(
        scheduler_jobs.update().where(scheduler_jobs.c.id == record_id).where(may_replace).values(**update_values)
    )
    return (result.rowcount or 0) > 0


def _row_to_record(row: Any) -> JobRecord:
    payload_raw = getattr(row, "payload", None)
    return JobRecord(
        id=row.id,
        category=row.category,
        channel_id=row.channel_id,
        status=row.status,
        created=row.created,
        updated=row.updated,
        workflow_count=int(row.workflow_count or 0),
        version=int(row.version or 1),
        payload=_loads_payload(payload_raw),
    )


def _ensure_index(engine: Engine, existing_indexes: list[Any], index_obj: Index, cols: list[str]) -> None:
    has_idx = any(
        idx.get("name") == index_obj.name or list(idx.get("column_names") or []) == cols for idx in existing_indexes
    )
    if not has_idx:
        index_obj.create(engine, checkfirst=True)


def _is_mysql_deadlock(exc: OperationalError) -> bool:
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", ())
    return bool(args and args[0] == 1213)


def _ensure_schema(engine: Engine) -> None:
    _metadata.create_all(engine)
    inspector = inspect(engine)
    if TABLE_NAME not in inspector.get_table_names():
        return
    columns = inspector.get_columns(TABLE_NAME)
    payload_col = next((c for c in columns if c["name"] == "payload"), None)
    if payload_col is None:
        col_type = "LONGTEXT" if engine.dialect.name == "mysql" else "TEXT"
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {TABLE_NAME} ADD COLUMN payload {col_type}"))
    elif engine.dialect.name == "mysql":
        col_type_name = str(payload_col.get("type") or "").split("(", 1)[0].strip().upper()
        if col_type_name in {"TEXT", "TINYTEXT", "MEDIUMTEXT"}:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {TABLE_NAME} MODIFY COLUMN payload LONGTEXT NULL"))

    existing_indexes = inspector.get_indexes(TABLE_NAME)
    _ensure_index(engine, existing_indexes, _channel_index, ["channel_id"])
    _ensure_index(engine, existing_indexes, _list_index, ["channel_id", "created", "id"])
    _ensure_index(engine, existing_indexes, _global_list_index, ["created", "id"])


class SqlJobStore(IJobStore):
    """Upsert job snapshots into ``scheduler_jobs`` (MySQL or PostgreSQL)."""

    def __init__(
        self,
        backend: Literal["postgres", "mysql"],
        *,
        ensure_schema: bool = True,
        **kwargs: Any,
    ) -> None:
        self._backend = backend
        self._engine = _engine_from_config(backend, **kwargs)
        if ensure_schema:
            _ensure_schema(self._engine)

    def put(self, record: JobRecord) -> bool:
        payload_json = _dumps_payload(record.payload)
        values = {
            "id": record.id,
            "category": record.category,
            "channel_id": record.channel_id,
            "status": record.status,
            "created": record.created,
            "updated": record.updated,
            "workflow_count": record.workflow_count,
            "version": record.version,
            "payload": payload_json,
        }
        allowed = list(existing_statuses_put_may_replace(record.status))
        may_replace = and_(
            scheduler_jobs.c.status.in_(allowed),
            scheduler_jobs.c.version == record.version,
        )
        next_version = record.version + 1
        update_values = {
            "category": record.category,
            "channel_id": record.channel_id,
            "status": record.status,
            "updated": record.updated,
            "workflow_count": record.workflow_count,
            "version": next_version,
            "payload": payload_json,
        }
        if self._engine.dialect.name == "postgresql":
            with self._engine.begin() as conn:
                stmt = (
                    pg_insert(scheduler_jobs)
                    .values(**values)
                    .on_conflict_do_update(
                        index_elements=[scheduler_jobs.c.id],
                        set_=update_values,
                        where=may_replace,
                    )
                    .returning(scheduler_jobs.c.id)
                )
                return conn.execute(stmt).first() is not None

        # Insert-first in an isolated transaction avoids MySQL InnoDB REPEATABLE READ
        # X,GAP locks from UPDATE-before-INSERT, and closing the failed tx before UPDATE
        # avoids S->X lock-conversion deadlocks on concurrent duplicate-key retries.
        _attempt = 0
        while True:
            try:
                try:
                    with self._engine.begin() as conn:
                        conn.execute(scheduler_jobs.insert().values(**values))
                    return True
                except IntegrityError:
                    with self._engine.begin() as conn:
                        return _update_if_allowed(conn, record.id, update_values, may_replace)
            except OperationalError as exc:
                if not _is_mysql_deadlock(exc) or _attempt >= 2:
                    raise
                _attempt += 1

    def get(self, job_id: str) -> JobRecord | None:
        with self._engine.connect() as conn:
            row = conn.execute(select(scheduler_jobs).where(scheduler_jobs.c.id == job_id)).first()
        if row is None:
            return None
        return _row_to_record(row)

    def delete(self, job_id: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(scheduler_jobs.delete().where(scheduler_jobs.c.id == job_id))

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
        stmt = select(scheduler_jobs)
        if channel_id is not None:
            stmt = stmt.where(scheduler_jobs.c.channel_id == channel_id)
        stmt = stmt.order_by(scheduler_jobs.c.created, scheduler_jobs.c.id)
        if offset > 0:
            stmt = stmt.offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).fetchall()
        return [_row_to_record(row) for row in rows]

    def clear(self) -> None:
        with self._engine.begin() as conn:
            conn.execute(scheduler_jobs.delete())

    def dispose(self) -> None:
        """Dispose the underlying SQLAlchemy connection pool."""
        self._engine.dispose()

    def close(self) -> None:
        """Alias for ``dispose()``."""
        self.dispose()

    def __enter__(self) -> SqlJobStore:
        return self

    def __exit__(self, *args: object) -> None:
        self.dispose()
