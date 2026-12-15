"""Build and package version metadata loader with fallback caching."""

from __future__ import annotations

import json
import platform
from threading import Lock
from typing import Any

from pypepper import __version__ as _PKG_VERSION


class Version:
    """Cached package and build version metadata reader."""

    def __init__(self) -> None:
        self._unknown = "unknown"
        self._version_info_filename = "git.json"
        self._version_info: dict[str, Any] | None = None
        self._cached_filename: str | None = None
        self._lock = Lock()

    def _fallback_info(self) -> dict[str, Any]:
        return {
            "version": _PKG_VERSION or self._unknown,
            "gitCommit": self._unknown,
            "commitTime": self._unknown,
            "buildTime": self._unknown,
            "pythonVersion": platform.python_version(),
        }

    def clear_cache(self) -> None:
        """Reset cached version metadata so the next lookup reloads from disk."""
        with self._lock:
            self._version_info = None
            self._cached_filename = None

    def get_version_info(self) -> dict[str, Any]:
        """Return cached version metadata, falling back to package version on missing/invalid ``git.json``."""
        with self._lock:
            target = self._version_info_filename
            if self._version_info is not None and self._cached_filename == target:
                return dict(self._version_info)
            try:
                with open(target, encoding="utf-8") as fd:
                    loaded = json.loads(fd.read())
                if not isinstance(loaded, dict):
                    raise ValueError("git.json root must be a JSON object")
                info = dict(loaded)
            except Exception:
                info = self._fallback_info()
            self._version_info = info
            self._cached_filename = target
            return dict(info)


version = Version()
