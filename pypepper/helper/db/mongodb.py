"""MongoDB / mongoengine connector helper."""

from __future__ import annotations

from abc import ABCMeta

from mongoengine import DEFAULT_CONNECTION_NAME, disconnect
from mongoengine import connect as connect_db
from mongoengine.connection import ConnectionFailure, get_connection
from pymongo.errors import PyMongoError

from pypepper.helper.db.interfaces import IConfig
from pypepper.helper.db.uri import validate_uri


class Config(IConfig, metaclass=ABCMeta):
    """
    MongoDB / mongoengine connection configuration.

    Note: ``auth_source`` defaults to ``"admin"`` for compatibility with cluster
    admin accounts. For database-scoped users (including the local ``devenv`` user
    ``test`` in database ``test``), set ``auth_source`` to the target database name
    or pass an explicit ``uri``.
    """

    auth_source: str = "admin"

    # Configuring a UUID Representation
    # Ref 1: https://github.com/MongoEngine/mongoengine/issues/2728
    # Ref 2: https://pymongo.readthedocs.io/en/stable/examples/uuid.html#configuring-uuid-representation
    uuid_representation: str = "standard"
    alias: str = DEFAULT_CONNECTION_NAME

    def __init__(
        self,
        uri: str | None = None,
        username: str | None = None,
        password: str | None = None,
        host: str | None = None,
        port: int = 27017,
        db: str | None = None,
        auth_source: str = "admin",
        uuid_representation: str = "standard",
        alias: str = DEFAULT_CONNECTION_NAME,
    ) -> None:
        super().__init__(
            uri=uri,
            username=username,
            password=password,
            host=host,
            port=port,
            db=db,
        )
        self.auth_source = auth_source
        self.uuid_representation = uuid_representation
        self.alias = alias


def _validate_alias(alias: object) -> str:
    if not isinstance(alias, str) or not alias.strip():
        raise ValueError("invalid mongodb alias")
    return alias


def _connect_kwargs(cfg: Config) -> dict[str, object]:
    kwargs: dict[str, object]
    if cfg.uri is not None and cfg.uri != "":
        kwargs = {
            "host": validate_uri(cfg.uri, backend="mongodb", allowed_schemes=("mongodb", "mongodb+srv")),
            "uuidRepresentation": cfg.uuid_representation,
        }
    elif cfg.username and cfg.password and cfg.host and cfg.db:
        kwargs = {
            "username": cfg.username,
            "password": cfg.password,
            "host": cfg.host,
            "port": cfg.port,
            "db": cfg.db,
            "authentication_source": cfg.auth_source,
            "uuidRepresentation": cfg.uuid_representation,
        }
    else:
        raise ValueError("mongodb connect requires uri=... or username, password, host, and db")

    alias = _validate_alias(getattr(cfg, "alias", DEFAULT_CONNECTION_NAME))
    if alias != DEFAULT_CONNECTION_NAME:
        kwargs["alias"] = alias
    return kwargs


def connect(cfg: Config) -> None:
    """Connect to MongoDB using a ``Config`` object."""
    if not cfg:
        raise ValueError("invalid database config")

    connect_db(**_connect_kwargs(cfg))


def ping(alias: str = DEFAULT_CONNECTION_NAME) -> bool:
    """Verify MongoDB connectivity via ``ping``; returns ``False`` if disconnected or broken."""
    validated_alias = _validate_alias(alias)
    try:
        client = get_connection(alias=validated_alias)
        client.admin.command("ping")
        return True
    except (ConnectionFailure, PyMongoError):
        return False


def close(alias: str = DEFAULT_CONNECTION_NAME) -> None:
    """Close only the target PyPepper MongoDB alias without affecting job store aliases."""
    disconnect(alias=_validate_alias(alias))
