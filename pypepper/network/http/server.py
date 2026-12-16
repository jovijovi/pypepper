"""FastAPI HTTP server run helpers (plain and TLS)."""

from __future__ import annotations

import socket as _socket_mod
import ssl
import sys
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any, cast

import uvicorn
import uvicorn.server
from fastapi import FastAPI
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.types import Lifespan

from pypepper.common.config import config
from pypepper.common.log import log
from pypepper.network.http.handlers import handlers
from pypepper.network.http.interfaces import ITaskHandler

DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT = 10
_ORIG_UVICORN_RUN = uvicorn.run
_STARTUP_FAILURE = int(getattr(uvicorn.server, "STARTUP_FAILURE", 3))

# Compatibility shell only — never registered. Prefer :func:`create_app`.
# ``run`` / ``run_without_tls`` / ``run_with_tls`` ignore this object.
app = FastAPI()


async def _disconnect_all_sse() -> None:
    from pypepper.network.http.sse.connection import connection_manager

    await connection_manager.disconnect_all()


class _GracefulSSEServer(uvicorn.Server):
    """Uvicorn Server subclass that disconnects active SSE streams before graceful drain waits."""

    async def shutdown(self, sockets: list[_socket_mod.socket] | None = None) -> None:
        try:
            await _disconnect_all_sse()
        except Exception as exc:
            log.error(f"Failed disconnecting SSE streams before shutdown: {exc}")
        await super().shutdown(sockets=sockets)


@dataclass(frozen=True, slots=True)
class _NetworkServerOptions:
    timeout_graceful_shutdown: int = DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT
    proxy_headers: bool = True
    forwarded_allow_ips: Any | None = None
    limit_concurrency: int | None = None
    h11_max_incomplete_event_size: int | None = None
    max_body_size_bytes: int | None = None


@asynccontextmanager
async def _default_lifespan(_application: FastAPI) -> AsyncIterator[None]:
    """Close active SSE streams cleanly during FastAPI lifespan shutdown."""
    try:
        yield
    finally:
        await _disconnect_all_sse()


def _compose_lifespan(user_lifespan: Lifespan[FastAPI]) -> Lifespan[FastAPI]:
    @asynccontextmanager
    async def _lifespan(application: FastAPI) -> AsyncIterator[Mapping[str, Any]]:
        cm = cast(AbstractAsyncContextManager[Mapping[str, Any]], user_lifespan(application))
        async with cm as state:
            try:
                yield state
            finally:
                # Disconnect SSE streams before user lifespan tears down shared resources.
                await _disconnect_all_sse()

    return _lifespan


def _parse_min_int(raw: Any, *, min_value: int) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        parsed = int(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed >= min_value else None


def _contains_wildcard_forwarded_ip(raw: Any) -> bool:
    if isinstance(raw, str):
        return "*" in [part.strip() for part in raw.split(",")]
    if isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        return any(isinstance(item, str) and item.strip() == "*" for item in raw)
    return False


def _read_uvicorn_network_options(*, warn_wildcard: bool = True) -> _NetworkServerOptions:
    """Read optional Uvicorn shutdown timeout, proxy, and limit config safely."""
    try:
        network_conf = config.require_yml_config().network
    except Exception:
        return _NetworkServerOptions()

    timeout_parsed = _parse_min_int(
        getattr(network_conf, "gracefulShutdownTimeoutSeconds", None),
        min_value=0,
    )
    timeout_graceful = DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT if timeout_parsed is None else timeout_parsed

    raw_proxy_headers = getattr(network_conf, "proxyHeaders", None)
    proxy_headers = bool(raw_proxy_headers) if isinstance(raw_proxy_headers, bool) else True

    raw_forwarded = getattr(network_conf, "forwardedAllowIps", None)
    forwarded_allow_ips = raw_forwarded if (raw_forwarded is not None and raw_forwarded != "") else None
    if (
        warn_wildcard
        and proxy_headers
        and forwarded_allow_ips is not None
        and _contains_wildcard_forwarded_ip(forwarded_allow_ips)
    ):
        log.warn(
            "network.forwardedAllowIps='*' trusts X-Forwarded-* headers from any client; "
            "restrict to trusted proxy IPs or set network.proxyHeaders: false"
        )

    limit_concurrency = _parse_min_int(getattr(network_conf, "limitConcurrency", None), min_value=1)
    h11_max_incomplete = _parse_min_int(getattr(network_conf, "h11MaxIncompleteEventSize", None), min_value=1)
    max_body_size_bytes = _parse_min_int(getattr(network_conf, "maxBodySizeBytes", None), min_value=1)
    return _NetworkServerOptions(
        timeout_graceful_shutdown=timeout_graceful,
        proxy_headers=proxy_headers,
        forwarded_allow_ips=forwarded_allow_ips,
        limit_concurrency=limit_concurrency,
        h11_max_incomplete_event_size=h11_max_incomplete,
        max_body_size_bytes=max_body_size_bytes,
    )


def _build_uvicorn_run_kwargs(
    host: str,
    port: int,
    *,
    opts: _NetworkServerOptions | None = None,
    **extra: Any,
) -> dict[str, Any]:
    resolved = opts if opts is not None else _read_uvicorn_network_options()
    run_kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "timeout_keep_alive": 30,
        "timeout_graceful_shutdown": resolved.timeout_graceful_shutdown,
        "proxy_headers": resolved.proxy_headers,
    }
    if resolved.forwarded_allow_ips is not None:
        run_kwargs["forwarded_allow_ips"] = resolved.forwarded_allow_ips
    if resolved.limit_concurrency is not None:
        run_kwargs["limit_concurrency"] = resolved.limit_concurrency
    if resolved.h11_max_incomplete_event_size is not None:
        run_kwargs["h11_max_incomplete_event_size"] = resolved.h11_max_incomplete_event_size
    run_kwargs.update(extra)
    return run_kwargs


def _tls12_ssl_context_factory(
    _cfg: uvicorn.Config,
    default_factory: Callable[[], ssl.SSLContext],
) -> ssl.SSLContext:
    """Enforce TLSv1.2+ as minimum protocol version on Uvicorn's SSLContext."""
    ctx = default_factory()
    if ctx.minimum_version < ssl.TLSVersion.TLSv1_2:
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def create_app(
    handlers_: ITaskHandler | None = None,
    *,
    lifespan: Lifespan[FastAPI] | None = None,
    max_body_size: int | None = None,
) -> FastAPI:
    """Build a new FastAPI app with handlers, middleware, and SSE-aware shutdown lifespan."""
    app_lifespan = _compose_lifespan(lifespan) if lifespan is not None else _default_lifespan
    effective_max_body = (
        _parse_min_int(max_body_size, min_value=1)
        if max_body_size is not None
        else _read_uvicorn_network_options(warn_wildcard=False).max_body_size_bytes
    )
    application = FastAPI(lifespan=app_lifespan)
    # Register inside RequestIdMiddleware / TracingMiddleware so 413 responses get X-Request-ID and status 413.
    if effective_max_body is not None:
        application.add_middleware(RequestBodyLimitMiddleware, max_body_size=effective_max_body)
    handlers.register_handlers(application, handlers_)
    handlers.use_middleware(application, handlers_)
    return application


def create_server(
    application: FastAPI,
    *,
    host: str = "0.0.0.0",
    port: int = 8000,
    **extra: Any,
) -> _GracefulSSEServer:
    """Build a :class:`_GracefulSSEServer` wrapping ``application`` with SSE pre-drain shutdown."""
    run_kwargs = _build_uvicorn_run_kwargs(host, port, **extra)
    cfg = uvicorn.Config(application, **run_kwargs)
    return _GracefulSSEServer(config=cfg)


def _serve_uvicorn(application: FastAPI, **run_kwargs: Any) -> None:
    if uvicorn.run is not _ORIG_UVICORN_RUN:
        uvicorn.run(application, **run_kwargs)
        return

    cfg = uvicorn.Config(application, **run_kwargs)
    srv = _GracefulSSEServer(config=cfg)
    with suppress(KeyboardInterrupt):
        srv.run()
    if not srv.started:
        sys.exit(_STARTUP_FAILURE)


def serve_app(
    application: FastAPI,
    *,
    host: str = "0.0.0.0",
    port: int = 8000,
    **extra: Any,
) -> None:
    """Serve an existing FastAPI ``application`` through PyPepper's graceful SSE server."""
    run_kwargs = _build_uvicorn_run_kwargs(host, port, **extra)
    _serve_uvicorn(application, **run_kwargs)


def run_without_tls(port: int, handlers_: ITaskHandler | None, host: str = "0.0.0.0") -> None:
    opts = _read_uvicorn_network_options()
    application = create_app(handlers_, max_body_size=opts.max_body_size_bytes)
    run_kwargs = _build_uvicorn_run_kwargs(host, port, opts=opts)
    _serve_uvicorn(application, **run_kwargs)


def run_with_tls(port: int, handlers_: ITaskHandler | None, host: str = "0.0.0.0") -> None:
    network_conf = config.require_yml_config().network
    https = network_conf.httpsServer
    cert_file = getattr(https, "certFile", None) or ""
    key_file = getattr(https, "keyFile", None) or ""
    ca_file = getattr(https, "caFile", None) or ""

    if not cert_file or not key_file:
        raise ValueError("HTTPS enabled but certFile/keyFile missing in network.httpsServer config")

    mutual_tls = bool(getattr(https, "mutualTLS", False))
    if mutual_tls and not ca_file:
        raise ValueError("HTTPS mutualTLS enabled but caFile missing in network.httpsServer config")

    opts = _read_uvicorn_network_options()
    application = create_app(handlers_, max_body_size=opts.max_body_size_bytes)
    tls_kwargs: dict[str, Any] = {
        "ssl_certfile": cert_file,
        "ssl_keyfile": key_file,
        "ssl_version": ssl.PROTOCOL_TLS_SERVER,
        "ssl_context_factory": _tls12_ssl_context_factory,
    }
    keyfile_password = getattr(https, "keyfilePassword", None)
    if isinstance(keyfile_password, str) and keyfile_password:
        tls_kwargs["ssl_keyfile_password"] = keyfile_password
    ciphers = getattr(https, "ciphers", None)
    if isinstance(ciphers, str) and ciphers.strip():
        tls_kwargs["ssl_ciphers"] = ciphers.strip()
    if mutual_tls:
        # CERT_REQUIRED: uvicorn defaults to CERT_NONE even when ca certs are set.
        tls_kwargs["ssl_ca_certs"] = ca_file
        tls_kwargs["ssl_cert_reqs"] = ssl.CERT_REQUIRED
    run_kwargs = _build_uvicorn_run_kwargs(host, port, opts=opts, **tls_kwargs)
    _serve_uvicorn(application, **run_kwargs)


def run(handlers_: ITaskHandler | None = None) -> None:
    network_conf = config.require_yml_config().network
    host = getattr(network_conf, "ip", None) or "0.0.0.0"
    if network_conf.httpServer.enable and network_conf.httpsServer.enable:
        raise RuntimeError("Both httpServer and httpsServer are enabled; enable only one")
    if network_conf.httpServer.enable:
        run_without_tls(network_conf.httpServer.port, handlers_, host=host)
    elif network_conf.httpsServer.enable:
        run_with_tls(network_conf.httpsServer.port, handlers_, host=host)
    else:
        raise RuntimeError("Neither httpServer nor httpsServer is enabled in config")
