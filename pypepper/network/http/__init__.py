"""FastAPI HTTP server helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypepper.common._optional import LazyExport, make_lazy_getattr

if TYPE_CHECKING:
    from pypepper.network.http import server

__getattr__ = make_lazy_getattr(
    __name__,
    {"server": LazyExport("pypepper.network.http.server", "http")},
)

__all__ = [
    "server",
]
