"""Thread-safe TTL cache set."""

from __future__ import annotations

import contextlib
from collections.abc import ItemsView, Iterator, KeysView, MutableMapping, ValuesView
from threading import RLock
from typing import Any

from cachetools import TTLCache

_MISSING = object()


class Cache(TTLCache):
    """
    Thread safe TTL cache
    """

    default_cache_maxsize = 128
    default_cache_ttl = 60

    def __init__(
        self,
        maxsize: int = default_cache_maxsize,
        ttl: float = default_cache_ttl,
    ) -> None:
        super().__init__(maxsize, ttl)
        self._lock = RLock()

    @property
    def currsize(self) -> int:
        with self._lock:
            return int(super().currsize)

    def _snapshot_dict_locked(self) -> dict[Any, Any]:
        snap: dict[Any, Any] = {}
        for key in super().__iter__():
            with contextlib.suppress(KeyError):
                snap[key] = super().__getitem__(key)
        return snap

    def __getitem__(self, key: Any) -> Any:
        with self._lock:
            return super().__getitem__(key)

    def __setitem__(self, key: Any, value: Any) -> None:
        with self._lock:
            super().__setitem__(key, value)

    def __delitem__(self, key: Any) -> None:
        with self._lock:
            super().__delitem__(key)

    def __contains__(self, key: Any) -> bool:
        with self._lock:
            return super().__contains__(key)

    def __len__(self) -> int:
        with self._lock:
            return super().__len__()

    def __iter__(self) -> Iterator[Any]:
        with self._lock:
            return iter(list(super().__iter__()))

    def __repr__(self) -> str:
        with self._lock:
            return super().__repr__()

    def keys(self) -> KeysView[Any]:
        with self._lock:
            return self._snapshot_dict_locked().keys()

    def values(self) -> ValuesView[Any]:
        with self._lock:
            return self._snapshot_dict_locked().values()

    def items(self) -> ItemsView[Any, Any]:
        with self._lock:
            return self._snapshot_dict_locked().items()

    def clear(self) -> None:
        with self._lock:
            super().clear()

    def setdefault(self, key: Any, default: Any = None) -> Any:
        with self._lock:
            return super().setdefault(key, default)

    def update(self, other: Any = (), /, **kwargs: Any) -> None:
        with self._lock:
            super().update(other, **kwargs)

    def pop(self, key: Any, default: Any = _MISSING) -> Any:
        with self._lock:
            if default is _MISSING:
                return super().pop(key)
            return super().pop(key, default)

    def popitem(self) -> tuple[Any, Any]:
        with self._lock:
            return super().popitem()

    def expire(self, time: float | None = None) -> list[tuple[Any, Any]]:
        with self._lock:
            return list(super().expire(time))

    def set(self, key: Any, value: Any) -> None:
        """
        Set key/value
        :param key: cache key
        :param value: cache value
        :return: None
        """

        with self._lock:
            try:
                self[key] = value
            except ValueError:
                return None

    def get(self, key: Any, default: Any = None) -> Any | None:
        """
        Get value
        :param key: cache key
        :param default: default value when missing
        :return: cache value
        """

        with self._lock:
            try:
                return self[key]
            except KeyError:
                return default


class CacheSet:
    """
    A thread safe TTL cache-set
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._cache_store: MutableMapping[str, Cache] = {}

    def new(
        self,
        name: str,
        maxsize: int = Cache.default_cache_maxsize,
        ttl: float = Cache.default_cache_ttl,
    ) -> Cache:
        """
        Return a named cache, creating it on first use.

        ``maxsize`` / ``ttl`` apply only when the name is created. If the name
        already exists, the existing cache is returned and those params are ignored.
        """

        with self._lock:
            existing = self._cache_store.get(name)
            if existing is None:
                existing = Cache(maxsize, ttl)
                self._cache_store[name] = existing
            return existing

    def get(self, name: str) -> Cache | None:
        """
        Get the cache from cache-set
        :param name: cache name
        :return: cache
        """

        with self._lock:
            return self._cache_store.get(name)

    def clear(self) -> None:
        """
        Clear cache-set cleanly, holding each child cache lock during clear.
        """

        with self._lock:
            caches = list(self._cache_store.values())
            self._cache_store.clear()
        for child_cache in caches:
            child_cache.clear()


def new_cache(
    maxsize: int = Cache.default_cache_maxsize,
    ttl: float = Cache.default_cache_ttl,
) -> Cache:
    """
    Create a standalone thread-safe TTL cache.
    :param maxsize: maximum cache capacity
    :param ttl: entry TTL in seconds
    :return: cache
    """

    return Cache(maxsize=maxsize, ttl=ttl)


def new_cache_set() -> CacheSet:
    """
    New cache-set.
    :return: cache-set.
    """

    return CacheSet()
