"""Helpers for lazy optional-extra module and attribute loading."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any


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
        raise missing_extra_error(feature or module_path, extra) from exc
    if attr is None:
        return module
    return getattr(module, attr)


def make_lazy_getattr(
    package_name: str,
    exports: Mapping[str, LazyExport],
) -> Callable[[str], Any]:
    """Return a PEP 562 ``__getattr__`` function backed by ``exports``."""

    def _getattr(name: str) -> Any:
        target = exports.get(name)
        if target is None:
            raise AttributeError(f"module {package_name!r} has no attribute {name!r}")
        return load_optional_module(
            target.module_path,
            target.extra,
            feature=f"{package_name}.{name}",
            attr=target.attr,
        )

    return _getattr
