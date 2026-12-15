"""Helpers for lazy optional-extra module and attribute loading."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

# Packages that are always part of core dependencies or pypepper itself.
# Missing submodules under these roots indicate internal bugs rather than missing extras.
_INTERNAL_OR_CORE_ROOTS: frozenset[str] = frozenset(
    {
        "pypepper",
        "cachetools",
        "cryptography",
        "loguru",
        "box",
        "yaml",
        "tzdata",
    }
)


@dataclass(frozen=True)
class LazyExport:
    """Declarative target for PEP 562 lazy package exports."""

    module_path: str
    extra: str
    attr: str | None = None


def missing_extra_error(feature: str, extra: str) -> ImportError:
    """Build a consistent ImportError instructing which optional extra to install."""
    noun = "extras" if "," in extra else "extra"
    return ImportError(f"{feature} requires the optional '{extra}' {noun}: pip install 'pypepper[{extra}]'")


def _should_translate_missing(exc: ModuleNotFoundError) -> bool:
    missing_name = exc.name
    if not missing_name:
        return False
    root = missing_name.split(".", 1)[0]
    return root not in _INTERNAL_OR_CORE_ROOTS and root not in sys.stdlib_module_names


def load_optional_module(
    module_path: str,
    extra: str,
    *,
    feature: str | None = None,
    attr: str | None = None,
) -> Any:
    """Import ``module_path`` (or ``attr`` on it) or raise an actionable ``ImportError``."""
    try:
        module = importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        if _should_translate_missing(exc):
            raise missing_extra_error(feature or module_path, extra) from exc
        raise
    if attr is None:
        return module
    return getattr(module, attr)


def make_lazy_getattr(
    package_name: str,
    exports: Mapping[str, LazyExport],
) -> Callable[[str], Any]:
    """Return a PEP 562 ``__getattr__`` function backed by ``exports`` with module caching."""

    def _getattr(name: str) -> Any:
        target = exports.get(name)
        if target is None:
            raise AttributeError(f"module {package_name!r} has no attribute {name!r}")
        value = load_optional_module(
            target.module_path,
            target.extra,
            feature=f"{package_name}.{name}",
            attr=target.attr,
        )
        pkg_mod = sys.modules.get(package_name)
        if pkg_mod is not None:
            pkg_mod.__dict__[name] = value
        return value

    return _getattr


def make_lazy_dir(
    package_name: str,
    exports: Mapping[str, LazyExport],
) -> Callable[[], list[str]]:
    """Return a PEP 562 ``__dir__`` combining loaded module globals with lazy exports."""

    def _dir() -> list[str]:
        pkg_mod = sys.modules.get(package_name)
        names = set(pkg_mod.__dict__.keys()) if pkg_mod is not None else set()
        names.update(exports.keys())
        return sorted(names)

    return _dir


def make_lazy_accessors(
    package_name: str,
    exports: Mapping[str, LazyExport],
) -> tuple[Callable[[str], Any], Callable[[], list[str]]]:
    """Return a PEP 562 ``(__getattr__, __dir__)`` pair backed by ``exports``."""
    return make_lazy_getattr(package_name, exports), make_lazy_dir(package_name, exports)
