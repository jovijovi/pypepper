"""Unit tests for helper MongoDB connect validation (no running server required)."""

import pytest

from pypepper.helper.db import mongodb


def test_mongodb_connect_requires_uri_or_discrete_fields():
    with pytest.raises(ValueError, match="uri=... or username, password, host, and db"):
        mongodb.connect(mongodb.Config(host="localhost"))


def test_mongodb_connect_rejects_empty_config():
    with pytest.raises(ValueError, match="invalid database config"):
        mongodb.connect(None)  # type: ignore[arg-type]


def test_mongodb_connect_uses_discrete_fields(monkeypatch):
    captured: dict[str, object] = {}

    def fake_connect_db(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(mongodb, "connect_db", fake_connect_db)
    mongodb.connect(
        mongodb.Config(
            username="u",
            password="p",
            host="localhost",
            port=27018,
            db="app",
            auth_source="admin",
        )
    )
    assert captured == {
        "username": "u",
        "password": "p",
        "host": "localhost",
        "port": 27018,
        "db": "app",
        "authentication_source": "admin",
        "uuidRepresentation": "standard",
    }


def test_mongodb_connect_forwards_custom_uuid_representation(monkeypatch):
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(mongodb, "connect_db", lambda **kwargs: calls.append(kwargs))

    mongodb.connect(
        mongodb.Config(
            uri="mongodb://u:p@localhost:27017/app",
            uuid_representation="pythonLegacy",
        )
    )
    mongodb.connect(
        mongodb.Config(
            username="u",
            password="p",
            host="localhost",
            db="app",
            uuid_representation="csharpLegacy",
        )
    )
    assert calls[0]["uuidRepresentation"] == "pythonLegacy"
    assert calls[1]["uuidRepresentation"] == "csharpLegacy"


def test_mongodb_connect_and_close_preserve_other_aliases(monkeypatch):
    from pypepper.scheduler.store import mongodb as store_mongodb

    connected: list[dict[str, object]] = []
    disconnected: list[str | None] = []
    store_disconnected: list[str | None] = []

    monkeypatch.setattr(mongodb, "connect_db", lambda **kwargs: connected.append(kwargs))
    monkeypatch.setattr(mongodb, "disconnect", lambda *, alias=None: disconnected.append(alias))
    monkeypatch.setattr(store_mongodb, "disconnect", lambda alias=None: store_disconnected.append(alias))
    monkeypatch.setattr(store_mongodb, "mongo_connect", lambda **kwargs: None)

    store = store_mongodb.MongoJobStore(uri="mongodb://u:p@localhost:27017/jobs")
    try:
        mongodb.connect(mongodb.Config(uri="mongodb://u:p@localhost:27017/app", alias="helper-custom"))
        assert connected[-1]["alias"] == "helper-custom"

        mongodb.close()
        mongodb.close("helper-custom")
        assert disconnected == ["default", "helper-custom"]
        assert store_mongodb._DEFAULT_ALIAS not in disconnected
    finally:
        store.close()
        assert store_disconnected == [store_mongodb._DEFAULT_ALIAS, store_mongodb._DEFAULT_ALIAS]


def test_mongodb_rejects_empty_alias():
    with pytest.raises(ValueError, match="alias"):
        mongodb.connect(mongodb.Config(uri="mongodb://u:p@localhost:27017/app", alias="  "))
    with pytest.raises(ValueError, match="alias"):
        mongodb.close("")


@pytest.mark.parametrize(
    "bad_uri",
    [
        "postgres://u:p@localhost/app",
        "mongodb+evil://u:p@localhost/app",
        "mongodb://u:p@localhost/app\n",
        " mongodb://u:p@localhost/app",
        "mongodb://u:p@localhost/my db",
        "   ",
        False,
        0,
        123,
    ],
)
def test_mongodb_rejects_malformed_or_wrong_scheme_uri(bad_uri):
    with pytest.raises(ValueError, match="uri"):
        mongodb.connect(mongodb.Config(uri=bad_uri, username="u", password="p", host="localhost", db="app"))


def test_mongodb_ping_handles_ok_and_failure(monkeypatch):
    from mongoengine.connection import ConnectionFailure

    class _FakeAdmin:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.commands: list[str] = []

        def command(self, name: str) -> dict[str, int]:
            self.commands.append(name)
            if self.fail:
                raise ConnectionFailure("down")
            return {"ok": 1}

    class _FakeClient:
        def __init__(self, fail: bool = False) -> None:
            self.admin = _FakeAdmin(fail=fail)

    ok_client = _FakeClient(fail=False)
    monkeypatch.setattr(mongodb, "get_connection", lambda *, alias: ok_client)
    assert mongodb.ping() is True
    assert ok_client.admin.commands == ["ping"]

    bad_client = _FakeClient(fail=True)
    monkeypatch.setattr(mongodb, "get_connection", lambda *, alias: bad_client)
    assert mongodb.ping("custom") is False

    with pytest.raises(ValueError, match="alias"):
        mongodb.ping("  ")
