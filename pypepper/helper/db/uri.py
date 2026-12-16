"""Build SQLAlchemy database URIs with quoted credentials."""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from urllib.parse import quote, urlencode


def _validate_no_control_chars(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"invalid {field}: expected string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"invalid control character in {field}")
    return value


def validate_uri(
    uri: object,
    *,
    backend: str,
    allowed_schemes: tuple[str, ...] | None = None,
    allow_driver_suffix: bool = False,
) -> str:
    """Validate an explicit DB URI for type, control chars, whitespace, and scheme."""
    if not isinstance(uri, str) or not uri:
        raise ValueError(f"invalid {backend} uri: expected non-empty string")
    _validate_no_control_chars(uri, f"{backend} uri")
    if any(ch.isspace() for ch in uri):
        raise ValueError(f"invalid {backend} uri: whitespace is not allowed")
    if allowed_schemes is not None:
        scheme = uri.split("://", 1)[0].lower() if "://" in uri else ""
        matched = scheme in allowed_schemes
        if not matched and allow_driver_suffix and "+" in scheme:
            matched = scheme.split("+", 1)[0] in allowed_schemes
        if not matched:
            raise ValueError(f"uri scheme {scheme!r} does not match backend {backend!r}")
    return uri


def _quote_component(value: str, field: str) -> str:
    _validate_no_control_chars(value, field)
    # RFC 3986 encoding preserves spaces as %20 instead of application/x-www-form-urlencoded '+'
    return quote(value, safe="")


def _validate_ipv6_host(inner: str, original_host: str) -> str:
    if any(ch in inner for ch in "/?#@\\[]"):
        raise ValueError(f"invalid host characters: {original_host!r}")
    if "%" in inner:
        addr_part, zone = inner.split("%", 1)
        if not zone or any(ch in zone for ch in "%:/?#@\\[]") or any(ch.isspace() for ch in zone):
            raise ValueError(f"invalid IPv6 zone in host: {original_host!r}")
    else:
        addr_part = inner
    try:
        addr = ipaddress.ip_address(addr_part)
    except ValueError as exc:
        raise ValueError(f"invalid IPv6 host: {original_host!r}") from exc
    if not isinstance(addr, ipaddress.IPv6Address):
        raise ValueError(f"bracketed host must be IPv6: {original_host!r}")
    return f"[{inner}]"


def _format_host(host: str) -> str:
    _validate_no_control_chars(host, "host")
    if not host or any(ch.isspace() for ch in host):
        raise ValueError("invalid host")

    if host.startswith("[") or host.endswith("]"):
        if not (host.startswith("[") and host.endswith("]")):
            raise ValueError(f"invalid bracketed host: {host!r}")
        return _validate_ipv6_host(host[1:-1], host)

    bare_addr: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        bare_addr = ipaddress.ip_address(host)
    except ValueError:
        bare_addr = None
    if isinstance(bare_addr, ipaddress.IPv6Address):
        return _validate_ipv6_host(host, host)

    if any(ch in host for ch in "/?#@:\\[]"):
        raise ValueError(f"invalid host characters: {host!r}")
    return host


def validate_port(port: int) -> int:
    """Validate that ``port`` is a non-boolean integer in the TCP port range ``1..65535``."""
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"invalid port: {port!r}")
    return port


_validate_port = validate_port


def _build_sql_uri(
    scheme: str,
    *,
    username: str,
    password: str,
    host: str,
    port: int,
    db: str,
    query_params: Mapping[str, str] | None = None,
) -> str:
    user = _quote_component(username, "username")
    pwd = _quote_component(password, "password")
    formatted_host = _format_host(host)
    valid_port = validate_port(port)
    _validate_no_control_chars(db, "db")
    if not db:
        raise ValueError("invalid db")
    encoded_db = quote(db, safe="")

    uri = f"{scheme}://{user}:{pwd}@{formatted_host}:{valid_port}/{encoded_db}"
    if query_params:
        cleaned = {
            _validate_no_control_chars(k, "query key"): _validate_no_control_chars(v, f"query parameter {k}")
            for k, v in query_params.items()
        }
        return f"{uri}?{urlencode(cleaned, quote_via=quote)}"
    return uri


def build_postgres_uri(
    *,
    username: str,
    password: str,
    host: str,
    port: int,
    db: str,
    sslmode: str | None = None,
) -> str:
    """Assemble a ``postgresql+psycopg`` URI with RFC 3986 quoting and safe query params."""
    params = {"sslmode": sslmode} if sslmode else None
    return _build_sql_uri(
        "postgresql+psycopg",
        username=username,
        password=password,
        host=host,
        port=port,
        db=db,
        query_params=params,
    )


def build_mysql_uri(
    *,
    username: str,
    password: str,
    host: str,
    port: int,
    db: str,
    charset: str = "utf8mb4",
) -> str:
    """Assemble a ``mysql+pymysql`` URI with RFC 3986 quoting and safe query params."""
    params = {"charset": charset} if charset else None
    return _build_sql_uri(
        "mysql+pymysql",
        username=username,
        password=password,
        host=host,
        port=port,
        db=db,
        query_params=params,
    )
