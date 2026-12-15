"""MySQL SQLAlchemy connector helper."""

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
from pypepper.helper.db.uri import build_mysql_uri


class Config(IConfig, metaclass=ABCMeta):
    charset: str = "utf8mb4"

    def __init__(
        self,
        uri: str | None = None,
        username: str | None = None,
        password: str | None = None,
        host: str | None = None,
        port: int = 3306,
        db: str | None = None,
        charset: str = "utf8mb4",
    ) -> None:
        super().__init__(
            uri=uri,
            username=username,
            password=password,
            host=host,
            port=port,
            db=db,
        )
        self.charset = charset


def connect(cfg: Config) -> Connection:
    """Connect to MySQL using a shared pooled Engine keyed by URI."""
    return connect_configured_sql(
        "mysql",
        cfg,
        create_engine,
        lambda c: build_mysql_uri(
            username=c.username,
            password=c.password,
            host=c.host,
            port=c.port,
            db=c.db,
            charset=c.charset,
        ),
    )


def ping(engine: Connection) -> bool:
    """Verify MySQL connectivity via ``SELECT 1``; returns ``False`` if closed or broken."""
    return ping_connection(engine)


def close(conn: Connection | None = None, *, dispose: bool = False) -> None:
    """Close a MySQL connection (or dispose all cached MySQL pools when ``conn`` is None)."""
    close_sql("mysql", conn, dispose=dispose)


def dispose(target: Connection | str | None = None) -> None:
    """Dispose pooled MySQL SQLAlchemy engines cleanly."""
    dispose_sql("mysql", target)
