"""Unit tests for SQLAlchemy URI builders (RFC 3986 quoting, IPv6, and injection guards)."""

from urllib.parse import unquote, urlsplit

import pytest
from sqlalchemy.engine import make_url

from pypepper.helper.db.uri import build_mysql_uri, build_postgres_uri


def test_build_postgres_uri_quotes_special_password():
    uri = build_postgres_uri(
        username="user@name",
        password="p@ss:w/ord",
        host="localhost",
        port=5432,
        db="app",
    )
    parts = urlsplit(uri)
    parsed = make_url(uri)
    assert parts.scheme == "postgresql+psycopg"
    assert parts.hostname == "localhost"
    assert parts.port == 5432
    assert parts.path == "/app"
    assert unquote(parts.username or "") == "user@name"
    assert unquote(parts.password or "") == "p@ss:w/ord"
    assert parsed.username == "user@name"
    assert parsed.password == "p@ss:w/ord"
    assert parsed.database == "app"


def test_build_postgres_uri_preserves_spaces_and_plus():
    uri = build_postgres_uri(
        username="u+name space",
        password="a#b+c d",
        host="localhost",
        port=5432,
        db="app",
    )
    assert "+" not in uri.split("://", 1)[1].split("@", 1)[0]
    parts = urlsplit(uri)
    parsed = make_url(uri)
    assert parts.fragment == ""
    assert parsed.username == "u+name space"
    assert parsed.password == "a#b+c d"
    assert "%20" in (parts.username or "")
    assert "%20" in (parts.password or "")
    assert "%23" in (parts.password or "")
    assert "%2B" in (parts.username or "") and "%2B" in (parts.password or "")


def test_build_postgres_uri_sslmode_query():
    uri = build_postgres_uri(
        username="u",
        password="p",
        host="db.example",
        port=5432,
        db="app",
        sslmode="require",
    )
    assert uri.endswith("?sslmode=require")
    assert make_url(uri).query == {"sslmode": "require"}


def test_build_postgres_uri_omits_query_without_sslmode():
    uri = build_postgres_uri(
        username="u",
        password="p",
        host="db.example",
        port=5432,
        db="app",
    )
    assert "?" not in uri
    assert make_url(uri).query == {}


def test_build_uri_blocks_parameter_and_fragment_injection():
    pg_uri = build_postgres_uri(
        username="u",
        password="p",
        host="db.example",
        port=5432,
        db="mydb?sslmode=disable#frag",
        sslmode="require&foo=bar",
    )
    parts = urlsplit(pg_uri)
    parsed = make_url(pg_uri)
    assert parts.fragment == ""
    assert parsed.database == "mydb?sslmode=disable#frag"
    assert dict(parsed.query) == {"sslmode": "require&foo=bar"}

    my_uri = build_mysql_uri(
        username="u",
        password="p",
        host="db.example",
        port=3306,
        db="app?charset=latin1",
        charset="utf8mb4&init_command=evil",
    )
    my_parsed = make_url(my_uri)
    assert my_parsed.database == "app?charset=latin1"
    assert dict(my_parsed.query) == {"charset": "utf8mb4&init_command=evil"}


@pytest.mark.parametrize("host_in", ["::1", "[::1]", "2001:db8::1", "[2001:db8::1]", "fe80::1%eth0", "[fe80::1%eth0]"])
def test_build_uri_formats_ipv6_hosts(host_in: str):
    expected_host = host_in.strip("[]")
    uri = build_postgres_uri(
        username="u",
        password="p",
        host=host_in,
        port=5432,
        db="app",
        sslmode="require",
    )
    parts = urlsplit(uri)
    parsed = make_url(uri)
    assert parts.hostname == expected_host
    assert parts.port == 5432
    assert parsed.host == expected_host
    assert parsed.database == "app"


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"host": "", "port": 5432, "db": "app"},
        {"host": "evil.com@other", "port": 5432, "db": "app"},
        {"host": "localhost:9999", "port": 5432, "db": "app"},
        {"host": "localhost/db", "port": 5432, "db": "app"},
        {"host": "localhost?x=1", "port": 5432, "db": "app"},
        {"host": "localhost\r\n", "port": 5432, "db": "app"},
        {"host": "[::1", "port": 5432, "db": "app"},
        {"host": "[not-ipv6]", "port": 5432, "db": "app"},
        {"host": "a[b]c", "port": 5432, "db": "app"},
        {"host": "a]b", "port": 5432, "db": "app"},
        {"host": "[::1%]", "port": 5432, "db": "app"},
        {"host": "[::1%foo:9999]", "port": 5432, "db": "app"},
        {"host": "[::1%eth0%bad]", "port": 5432, "db": "app"},
        {"host": "::1%", "port": 5432, "db": "app"},
        {"host": "::1%foo?a=1", "port": 5432, "db": "app"},
        {"host": "::1%foo#frag", "port": 5432, "db": "app"},
        {"host": "::1%foo@evil", "port": 5432, "db": "app"},
        {"host": "::1%a[b]c", "port": 5432, "db": "app"},
        {"host": "fe80::1%foo:9999", "port": 5432, "db": "app"},
        {"host": "::1%eth0%bad", "port": 5432, "db": "app"},
        {"host": "localhost", "port": 0, "db": "app"},
        {"host": "localhost", "port": 70000, "db": "app"},
        {"host": "localhost", "port": True, "db": "app"},
        {"host": "localhost", "port": 5432, "db": ""},
        {"host": "localhost", "port": 5432, "db": "app\x00"},
    ],
)
def test_build_uri_rejects_malformed_host_port_or_control_chars(bad_kwargs: dict):
    with pytest.raises(ValueError):
        build_postgres_uri(username="u", password="p", **bad_kwargs)


def test_build_mysql_uri_quotes_special_password():
    uri = build_mysql_uri(
        username="u:ser",
        password="p@ss/word space",
        host="127.0.0.1",
        port=3306,
        db="app",
        charset="utf8mb4",
    )
    parts = urlsplit(uri)
    parsed = make_url(uri)
    assert parts.scheme == "mysql+pymysql"
    assert parts.hostname == "127.0.0.1"
    assert parts.port == 3306
    assert parts.path == "/app"
    assert dict(parsed.query) == {"charset": "utf8mb4"}
    assert parsed.username == "u:ser"
    assert parsed.password == "p@ss/word space"


def test_build_uri_ipv6_zone_and_space_query_encoding():
    uri = build_postgres_uri(
        username="u",
        password="p",
        host="[fe80::1%eth0]",
        port=5432,
        db="app",
        sslmode="verify full",
    )
    assert "[fe80::1%eth0]:5432" in uri
    assert "sslmode=verify%20full" in uri


def test_build_uri_rejects_non_string_component_and_bracketed_ipv4():
    with pytest.raises(ValueError, match="expected string"):
        build_postgres_uri(username=123, password="p", host="localhost", port=5432, db="app")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="bracketed host must be IPv6"):
        build_postgres_uri(username="u", password="p", host="[127.0.0.1]", port=5432, db="app")
