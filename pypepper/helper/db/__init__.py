"""Database connector helpers (MySQL, PostgreSQL, MongoDB)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypepper.common._optional import LazyExport, make_lazy_accessors

_LAZY_EXPORTS = {
    "mysql": LazyExport("pypepper.helper.db.mysql", "sql"),
    "postgres": LazyExport("pypepper.helper.db.postgres", "sql"),
    "mongodb": LazyExport("pypepper.helper.db.mongodb", "mongo"),
}

if TYPE_CHECKING:
    from pypepper.helper.db import mongodb, mysql, postgres
else:
    __getattr__, __dir__ = make_lazy_accessors(__name__, _LAZY_EXPORTS)

__all__ = [
    "mongodb",
    "mysql",
    "postgres",
]
