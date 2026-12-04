"""Database connector helpers (MySQL, PostgreSQL, MongoDB)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypepper.common._optional import LazyExport, make_lazy_getattr

if TYPE_CHECKING:
    from pypepper.helper.db import mongodb, mysql, postgres

__getattr__ = make_lazy_getattr(
    __name__,
    {
        "mysql": LazyExport("pypepper.helper.db.mysql", "sql"),
        "postgres": LazyExport("pypepper.helper.db.postgres", "sql"),
        "mongodb": LazyExport("pypepper.helper.db.mongodb", "mongo"),
    },
)

__all__ = [
    "mongodb",
    "mysql",
    "postgres",
]
