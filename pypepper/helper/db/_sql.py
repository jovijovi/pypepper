"""Shared SQLAlchemy connection utilities for MySQL and PostgreSQL helpers."""

from __future__ import annotations

import atexit
import contextlib
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from pypepper.helper.db.uri import validate_uri


@dataclass(frozen=True, slots=True)
class _EngineEntry:
    factory: Callable[..., Engine]
    engine: Engine


@dataclass(frozen=True, slots=True)
class _ConnMeta:
    backend: str
    uri: str
    engine: Engine


_POOL_LOCK = RLock()
_ENGINE_CACHE: dict[tuple[str, str], _EngineEntry] = {}
_CONN_META: dict[int, _ConnMeta] = {}


def _dispose_engine_quietly(engine: Any) -> None:
    dispose_fn = getattr(engine, "dispose", None)
    if callable(dispose_fn):
        with contextlib.suppress(SQLAlchemyError, Exception):
            dispose_fn()


def _drop_conn_meta(conn_id: int) -> None:
    with _POOL_LOCK:
        _CONN_META.pop(conn_id, None)


def _purge_conn_meta(predicate: Callable[[_ConnMeta], bool]) -> None:
    stale_ids = [cid for cid, meta in _CONN_META.items() if predicate(meta)]
    for cid in stale_ids:
        _CONN_META.pop(cid, None)


def _evict_matching_engines(
    backend: str,
    *,
    uri: str | None = None,
    engine: Engine | None = None,
) -> list[Engine]:
    keys = [
        key
        for key, entry in _ENGINE_CACHE.items()
        if key[0] == backend and (uri is None or key[1] == uri) and (engine is None or entry.engine is engine)
    ]
    evicted = [_ENGINE_CACHE.pop(key).engine for key in keys]
    if evicted:
        evicted_ids = {id(eng) for eng in evicted}
        _purge_conn_meta(lambda meta: meta.backend == backend and id(meta.engine) in evicted_ids)
    elif uri is not None:
        _purge_conn_meta(lambda meta: meta.backend == backend and meta.uri == uri)
    elif engine is None:
        _purge_conn_meta(lambda meta: meta.backend == backend)
    return evicted


def require_discrete_sql_fields(cfg: Any) -> tuple[str, str, str, str]:
    """Validate discrete SQL connection fields without ``assert`` (``-O`` safe)."""
    if not cfg.username:
        raise ValueError("invalid username")
    if not cfg.password:
        raise ValueError("invalid password")
    if not cfg.host:
        raise ValueError("invalid host")
    if not cfg.db:
        raise ValueError("invalid db")
    return str(cfg.username), str(cfg.password), str(cfg.host), str(cfg.db)


_ALLOWED_URI_SCHEMES: dict[str, tuple[str, ...]] = {
    "mysql": ("mysql",),
    "postgres": ("postgresql", "postgres"),
}


def validate_configured_uri(backend: str, uri: object) -> str:
    """Validate an explicit URI string for control characters and matching backend scheme."""
    return validate_uri(
        uri,
        backend=backend,
        allowed_schemes=_ALLOWED_URI_SCHEMES.get(backend),
        allow_driver_suffix=True,
    )


def connect_configured_sql(
    backend: str,
    cfg: Any,
    engine_factory: Callable[..., Engine],
    uri_builder: Callable[[Any], str],
) -> Connection:
    """Validate ``cfg``, resolve its SQLAlchemy URI, and return a pooled Connection."""
    if not cfg:
        raise ValueError("invalid database config")
    if cfg.uri is not None and cfg.uri != "":
        validated_uri = validate_configured_uri(backend, cfg.uri)
        return connect_sql(backend, validated_uri, engine_factory)
    require_discrete_sql_fields(cfg)
    return connect_sql(backend, uri_builder(cfg), engine_factory)


def connect_sql(
    backend: str,
    uri: str,
    engine_factory: Callable[..., Engine],
) -> Connection:
    """Create or reuse a pooled Engine for ``(backend, uri)`` and open a Connection."""
    key = (backend, uri)
    with _POOL_LOCK:
        entry = _ENGINE_CACHE.get(key)
        engine = entry.engine if entry is not None and entry.factory is engine_factory else None

    if engine is None:
        candidate = engine_factory(uri, pool_pre_ping=True)
        stale_engine: Engine | None = None
        with _POOL_LOCK:
            entry = _ENGINE_CACHE.get(key)
            if entry is not None and entry.factory is engine_factory:
                engine = entry.engine
                stale_engine = candidate
            else:
                if entry is not None:
                    stale_engine = entry.engine
                engine = candidate
                _ENGINE_CACHE[key] = _EngineEntry(factory=engine_factory, engine=engine)
        if stale_engine is not None:
            _dispose_engine_quietly(stale_engine)

    conn = engine.connect()
    try:
        weakref.finalize(conn, _drop_conn_meta, id(conn))
    except TypeError:
        return conn
    with _POOL_LOCK:
        _CONN_META[id(conn)] = _ConnMeta(backend=backend, uri=uri, engine=engine)
    return conn


def close_sql(
    backend: str,
    conn: Connection | None = None,
    *,
    dispose: bool = False,
) -> None:
    """Close a connection (or dispose all pooled engines for ``backend`` when ``conn`` is None)."""
    if conn is None:
        dispose_sql(backend)
        return

    evicted: list[Engine] = []
    target_engine: Any = None
    with _POOL_LOCK:
        meta = _CONN_META.get(id(conn))
        if meta is not None and meta.backend != backend:
            raise ValueError(f"connection belongs to backend {meta.backend!r}, not {backend!r}")
        if dispose:
            target_engine = meta.engine if meta is not None else getattr(conn, "engine", None)
            if target_engine is not None:
                for (entry_backend, _), entry in _ENGINE_CACHE.items():
                    if entry.engine is target_engine and entry_backend != backend:
                        raise ValueError(f"connection engine belongs to backend {entry_backend!r}, not {backend!r}")
                evicted = _evict_matching_engines(
                    backend,
                    uri=meta.uri if meta is not None else None,
                    engine=target_engine,
                )
            _CONN_META.pop(id(conn), None)

    close_fn = getattr(conn, "close", None)
    if callable(close_fn) and not getattr(conn, "closed", False):
        close_fn()

    if dispose:
        disposed_ids: set[int] = set()
        for eng in evicted:
            disposed_ids.add(id(eng))
            _dispose_engine_quietly(eng)
        if target_engine is not None and id(target_engine) not in disposed_ids:
            _dispose_engine_quietly(target_engine)


def dispose_sql(
    backend: str,
    target: Connection | str | None = None,
) -> None:
    """Dispose pooled engines for ``backend`` (all, by URI, or for a Connection)."""
    if target is not None and not isinstance(target, str):
        close_sql(backend, target, dispose=True)
        return

    with _POOL_LOCK:
        engines_to_dispose = _evict_matching_engines(backend, uri=target)

    for eng in engines_to_dispose:
        _dispose_engine_quietly(eng)


def dispose_all_sql() -> None:
    """Dispose all cached helper SQLAlchemy engines across all backends."""
    with _POOL_LOCK:
        engines = [entry.engine for entry in _ENGINE_CACHE.values()]
        _ENGINE_CACHE.clear()
        _CONN_META.clear()
    for eng in engines:
        _dispose_engine_quietly(eng)


atexit.register(dispose_all_sql)


def ping_connection(engine: Connection) -> bool:
    """Probe a SQLAlchemy connection with ``SELECT 1`` without leaking autobegin state."""
    if not engine:
        raise ValueError("invalid engine")
    if engine.closed:
        return False
    had_transaction = engine.in_transaction()
    try:
        result = engine.execute(text("SELECT 1"))
        close_result = getattr(result, "close", None)
        if callable(close_result):
            close_result()
        return True
    except SQLAlchemyError:
        return False
    finally:
        if not had_transaction and not engine.closed and engine.in_transaction():
            with contextlib.suppress(SQLAlchemyError):
                engine.rollback()
