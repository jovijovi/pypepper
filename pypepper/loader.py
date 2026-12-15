"""Named module loader registry singleton."""

from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from typing import Any

from pypepper.errors import ERROR_INVALID_LOADER, ERROR_INVALID_MODULE_NAME, ERROR_NOT_FOUND_MODULE
from pypepper.exceptions import InternalException


class Loader:
    """Thread-safe singleton registry for deferred module loader callables."""

    _instance: Loader | None = None
    _init_lock = Lock()
    _lock: Lock
    _module_loader_mapper: dict[str, Callable[[], Any]]

    def __new__(cls) -> Loader:
        with cls._init_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._lock = Lock()
                inst._module_loader_mapper = {}
                cls._instance = inst
            return cls._instance

    def __init__(self) -> None:
        pass

    def register(self, module_name: str, func: Callable[[], Any]) -> None:
        """Register ``func`` for ``module_name`` (ignores duplicate registrations)."""
        if not module_name:
            raise InternalException(ERROR_INVALID_MODULE_NAME)

        if func is None:
            raise InternalException(ERROR_INVALID_LOADER)

        with self._lock:
            if module_name in self._module_loader_mapper:
                return

            self._module_loader_mapper[module_name] = func

    def load(self, module_name: str, func: Callable[[], Any] | None = None) -> Any:
        """Load ``module_name`` outside the registry lock (optionally registering ``func`` first)."""
        if not module_name:
            raise InternalException(ERROR_INVALID_MODULE_NAME)

        with self._lock:
            if func is not None and module_name not in self._module_loader_mapper:
                self._module_loader_mapper[module_name] = func

            if module_name not in self._module_loader_mapper:
                raise InternalException(ERROR_NOT_FOUND_MODULE)

            loader_func = self._module_loader_mapper[module_name]

        return loader_func()


loader = Loader()
