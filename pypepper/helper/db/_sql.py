"""Shared SQLAlchemy connection utilities for MySQL and PostgreSQL helpers."""

from __future__ import annotations

import contextlib

from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError


def ping_connection(engine: Connection) -> bool:
    """Probe a SQLAlchemy connection with ``SELECT 1`` without leaking autobegin state."""
    if not engine:
        raise ValueError("invalid engine")
    if engine.closed:
        return False
    had_transaction = engine.in_transaction()
    try:
        engine.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError:
        return False
    finally:
        if not had_transaction and not engine.closed and engine.in_transaction():
            with contextlib.suppress(SQLAlchemyError):
                engine.rollback()
