"""Pluggable job persistence (memory / postgres / mysql / mongodb)."""

from __future__ import annotations

from threading import Lock
from typing import Any, Literal, cast

from pypepper.common._optional import load_optional_module
from pypepper.common.log import log
from pypepper.scheduler.store.interfaces import IJobStore, JobRecord
from pypepper.scheduler.store.memory import InMemoryJobStore

Backend = Literal["memory", "postgres", "mysql", "mongodb"]
_VALID_BACKENDS: frozenset[str] = frozenset({"memory", "postgres", "mysql", "mongodb"})

_job_store: IJobStore = InMemoryJobStore()
_store_lock = Lock()
_mismatch_warned = False
_mismatch_warn_lock = Lock()


def get_job_store() -> IJobStore:
    """Return the currently active process-wide ``IJobStore``."""
    with _store_lock:
        return _job_store


def _dispose_store(store: IJobStore | None) -> None:
    if store is None:
        return
    dispose_fn = getattr(store, "dispose", None)
    if callable(dispose_fn):
        try:
            dispose_fn()
        except Exception as exc:
            log.warn(f"Failed to dispose replaced job store {type(store).__name__}: {exc}")
        return
    close_fn = getattr(store, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception as exc:
            log.warn(f"Failed to close replaced job store {type(store).__name__}: {exc}")


# Module-level handle used by Job.save (updated via set_job_store).
job_store: IJobStore = _job_store


def _yaml_declared_job_store_backend() -> str | None:
    """Return YAML ``scheduler.jobStore.backend`` if present, else ``None``."""
    from pypepper.common.config import config as app_config

    yml = app_config.get_yml_config()
    if yml is None or not hasattr(yml, "scheduler") or yml.scheduler is None:
        return None
    job_store_cfg = getattr(yml.scheduler, "jobStore", None)
    if job_store_cfg is None:
        return None
    backend = getattr(job_store_cfg, "backend", None)
    if backend is None:
        return None
    name = str(backend).strip()
    return name or None


def _warn_durable_vs_memory_once(declared: str) -> None:
    """One-shot warn when YAML declares durable but an in-memory store is installed."""
    global _mismatch_warned
    with _mismatch_warn_lock:
        if _mismatch_warned:
            return
        _mismatch_warned = True
    log.warn(
        f"scheduler.jobStore.backend={declared!r} is declared in YAML, but an "
        "in-memory job store was installed via set_job_store/configure_job_store; "
        "Job.save will not persist to that durable backend. "
        "If durable storage is intended, call setup_from_config(...) or "
        f"configure_job_store({declared!r}, ...)."
    )


def reset_job_store_mismatch_warning() -> None:
    """Reset the durable-vs-memory mismatch one-shot warn (tests)."""
    global _mismatch_warned
    with _mismatch_warn_lock:
        _mismatch_warned = False


def _mark_job_store_applied() -> None:
    from pypepper.common.config import config as app_config

    app_config.mark_scheduler_job_store_applied()


def set_job_store(store: IJobStore, *, dispose_previous: bool = True) -> None:
    """Replace the process-wide job store and clear any deferred durable YAML flag."""
    global _job_store, job_store
    if isinstance(store, InMemoryJobStore):
        declared = _yaml_declared_job_store_backend()
        if declared is not None and declared.strip().lower() not in ("", "memory"):
            _warn_durable_vs_memory_once(declared)
    with _store_lock:
        prev = _job_store
        _job_store = store
        job_store = store
    _mark_job_store_applied()
    if dispose_previous and prev is not store:
        _dispose_store(prev)


def reset_job_store() -> None:
    """
    Reset to a fresh in-memory store (tests / process reset).

    Does **not** acknowledge a deferred durable YAML backend: if the current
    config still declares a non-memory ``jobStore``, deferred fail-fast is
    re-armed so ``Job.save`` cannot silently use memory.

    Also clears the durable-vs-memory mismatch one-shot so a later explicit
    memory install can warn again for the new cycle.
    """
    global _job_store, job_store
    fresh = InMemoryJobStore()
    with _store_lock:
        prev = _job_store
        _job_store = fresh
        job_store = fresh
    _dispose_store(prev)
    reset_job_store_mismatch_warning()
    from pypepper.common.config import config as app_config

    app_config.refresh_scheduler_job_store_deferred()


def configure_job_store(backend: Backend = "memory", **kwargs: Any) -> IJobStore:
    """
    Build and install a job store.

    Parameters
    ----------
    backend:
        ``memory`` | ``postgres`` | ``mysql`` | ``mongodb``
    **kwargs:
        Connection options forwarded to the backend (e.g. ``uri``, ``host``,
        ``port``, ``username``, ``password``, ``db``).
    """
    if backend == "memory":
        store: IJobStore = InMemoryJobStore()
    elif backend in ("postgres", "mysql"):
        sql_job_store_cls = load_optional_module(
            "pypepper.scheduler.store.sql",
            "sql",
            feature=f"{backend!r} job store",
            attr="SqlJobStore",
        )
        store = sql_job_store_cls(backend=backend, **kwargs)
    elif backend == "mongodb":
        mongo_mod = load_optional_module(
            "pypepper.scheduler.store.mongodb",
            "mongo",
            feature="'mongodb' job store",
        )
        mongo_job_store_cls = mongo_mod.MongoJobStore
        if not kwargs.get("uri") and not (
            kwargs.get("username") and kwargs.get("password") and kwargs.get("host") and kwargs.get("db")
        ):
            raise ValueError("mongodb job store requires uri=... or username, password, host, and db")
        target_alias = kwargs.get("alias") or mongo_mod._DEFAULT_ALIAS
        prev_store = get_job_store()
        if isinstance(prev_store, mongo_job_store_cls) and prev_store._alias == target_alias:
            prev_store.close()
        store = mongo_job_store_cls(**kwargs)
    else:
        raise ValueError(f"unsupported job store backend: {backend!r}")

    set_job_store(store)
    return store


def setup_from_config(yml_config: Any | None = None) -> None:
    """Configure job store from YAML ``scheduler.jobStore`` (optional)."""
    if yml_config is None or not hasattr(yml_config, "scheduler"):
        return
    scheduler_cfg = yml_config.scheduler
    if scheduler_cfg is None or not hasattr(scheduler_cfg, "jobStore"):
        return
    store_cfg = scheduler_cfg.jobStore
    if store_cfg is None:
        return

    backend_raw = getattr(store_cfg, "backend", None) or "memory"
    if backend_raw not in _VALID_BACKENDS:
        raise ValueError(f"unsupported job store backend: {backend_raw!r}")
    backend = cast(Backend, backend_raw)
    # Avoid wiping an existing in-memory store when config still says memory.
    if backend == "memory" and isinstance(get_job_store(), InMemoryJobStore):
        _mark_job_store_applied()
        return

    kwargs: dict[str, Any] = {}
    for key in (
        "uri",
        "host",
        "port",
        "username",
        "password",
        "db",
        "sslmode",
        "charset",
        "auth_source",
        "ensure_schema",
    ):
        if hasattr(store_cfg, key):
            value = getattr(store_cfg, key)
            if value is not None:
                kwargs[key] = value

    configure_job_store(backend, **kwargs)


__all__ = [
    "Backend",
    "IJobStore",
    "InMemoryJobStore",
    "JobRecord",
    "configure_job_store",
    "get_job_store",
    "job_store",
    "reset_job_store",
    "set_job_store",
    "setup_from_config",
]
