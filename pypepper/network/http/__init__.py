"""FastAPI HTTP server helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypepper.common._optional import LazyExport, make_lazy_accessors

_LAZY_EXPORTS = {
    "server": LazyExport("pypepper.network.http.server", "http"),
}

if TYPE_CHECKING:
    from pypepper.network.http import server
else:
    __getattr__, __dir__ = make_lazy_accessors(__name__, _LAZY_EXPORTS)

__all__ = [
    "server",
]
