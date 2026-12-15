"""PostgreSQL SQLAlchemy connector helper."""

from __future__ import annotations

from abc import ABCMeta

from sqlalchemy import Connection, create_engine

from pypepper.helper.db._sql import (
    close_sql,
    connect_configured_sql,
    dispose_sql,
    ping_connection,
)
from pypepper.helper.db.interfaces import IConfig
from pypepper.helper.db.uri import build_postgres_uri


class Config(IConfig, metaclass=ABCMeta):
    sslmode: str | None = None

    def __init__(
        self,
        uri: str | None = None,
        username: str | None = None,
        password: str | None = None,
        host: str | None = None,
        port: int = 5432,
        db: str | None = None,
        sslmode: str | None = None,
    ) -> None:
        super().__init__(
            uri=uri,
            username=username,
            password=password,
            host=host,
            port=port,
            db=db,
        )
        self.sslmode = sslmode


def connect(cfg: Config) -> Connection:
    """Connect to PostgreSQL using a shared pooled Engine keyed by URI."""
    return connect_configured_sql(
        "postgres",
        cfg,
        create_engine,
        lambda c: build_postgres_uri(
            username=c.username,
            password=c.password,
            host=c.host,
            port=c.port,
            db=c.db,
            sslmode=c.sslmode,
        ),
    )


def ping(engine: Connection) -> bool:
    """Verify PostgreSQL connectivity via ``SELECT 1``; returns ``False`` if closed or broken."""
    return ping_connection(engine)


def close(conn: Connection | None = None, *, dispose: bool = False) -> None:
    """Close a PostgreSQL connection (or dispose all cached PostgreSQL pools when ``conn`` is None)."""
    close_sql("postgres", conn, dispose=dispose)


def dispose(target: Connection | str | None = None) -> None:
    """Dispose pooled PostgreSQL SQLAlchemy engines cleanly."""
    dispose_sql("postgres", target)
